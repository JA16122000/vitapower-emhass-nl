# Modified for VitaPower NL: support sensor-only setup. See WIJZIGINGEN.txt.
"""Config flow for AlphaESS VitaPower batteries."""

from collections.abc import Mapping
import logging
from typing import Any, override

from modbus_connection import ModbusError, ModbusTcpParams
import probatio

from homeassistant.components.modbus import async_get_temporary_unit
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
)

from .const import CONF_READ_ONLY, CONF_UNIT_ID, DEFAULT_NAME, DEFAULT_PORT, DOMAIN
from .passive import ReadOnlyBus
from .vendor.alphaess_modbus_vitapower import NotAVitaPowerError, VitaPower

_LOGGER = logging.getLogger(__name__)

# The unit id every VitaPower answers on.
DEFAULT_UNIT_ID = 85

ENDPOINT_FIELDS = {
    probatio.Required(CONF_HOST): TextSelector(),
    probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.All(
        NumberSelector(NumberSelectorConfig(mode=NumberSelectorMode.BOX, min=1, max=65535)),
        probatio.Coerce(int),
    ),
    probatio.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): probatio.All(
        NumberSelector(NumberSelectorConfig(mode=NumberSelectorMode.BOX, min=1, max=247)),
        probatio.Coerce(int),
    ),
}
ENDPOINT_SCHEMA = probatio.Schema(ENDPOINT_FIELDS)
STEP_USER_DATA_SCHEMA = probatio.Schema({
    **ENDPOINT_FIELDS,
    probatio.Required(CONF_READ_ONLY, default=False): BooleanSelector(),
})


async def _async_probe(hass: HomeAssistant, data: Mapping[str, Any]) -> VitaPower:
    """Connect to the battery and identify it, or raise."""
    async with async_get_temporary_unit(
        hass,
        ModbusTcpParams(host=data[CONF_HOST], port=data[CONF_PORT]),
        data[CONF_UNIT_ID],
    ) as unit:
        probe = ReadOnlyBus(unit) if data.get(CONF_READ_ONLY) else unit
        return await VitaPower.async_detect(probe)


class VitaPowerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle an AlphaESS VitaPower config flow."""

    VERSION = 1

    async def async_step_import(self, data: dict[str, Any]) -> ConfigFlowResult:
        """The installer may only add a new, explicitly read-only device."""
        if (not isinstance(data, Mapping) or data.get(CONF_READ_ONLY) is not True
                or set(data) - {CONF_HOST, CONF_PORT, CONF_UNIT_ID, CONF_READ_ONLY}):
            return self.async_abort(reason="invalid_import")
        host = data.get(CONF_HOST)
        port = data.get(CONF_PORT, DEFAULT_PORT)
        unit_id = data.get(CONF_UNIT_ID, DEFAULT_UNIT_ID)
        if (not isinstance(host, str) or not host or len(host) > 253
                or not host.isprintable() or any(ch.isspace() or ch in "/@?#" for ch in host)
                or type(port) is not int or not 1 <= port <= 65535
                or type(unit_id) is not int or not 1 <= unit_id <= 247):
            return self.async_abort(reason="invalid_import")
        endpoint = {CONF_HOST: host, CONF_PORT: port, CONF_UNIT_ID: unit_id, CONF_READ_ONLY: True}
        # Avoid a second TCP session to a configured endpoint, even if disabled.
        if any(entry.data.get(CONF_HOST) == host and entry.data.get(CONF_PORT) == port
               for entry in self.hass.config_entries.async_entries(DOMAIN)):
            return self.async_abort(reason="already_configured")
        device, errors, _ = await self._async_validate(endpoint)
        if device is None:
            return self.async_abort(reason=errors["base"])
        await self.async_set_unique_id(device.serial_number)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=DEFAULT_NAME, data=endpoint)

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask where the battery is, then probe it."""
        if any(entry.data.get(CONF_READ_ONLY) is True
               for entry in self.hass.config_entries.async_entries("vitapower_setup")):
            return await self.async_step_monitor(user_input)
        return await self._async_add_device("user", user_input)

    async def async_step_monitor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Keep the installer's read-only choice even during a manual retry."""
        return await self._async_add_device("monitor", user_input)

    async def _async_add_device(
        self, step: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {}
        if user_input is not None:
            if step == "monitor":
                user_input = {**user_input, CONF_READ_ONLY: True}
            device, errors, description_placeholders = await self._async_validate(
                user_input
            )
            if device is not None:
                await self.async_set_unique_id(device.serial_number)
                # A duplicate onboarding attempt must not change access mode.
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=DEFAULT_NAME, data=user_input)

        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                ENDPOINT_SCHEMA if step == "monitor" else STEP_USER_DATA_SCHEMA,
                user_input or {},
            ),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Point an existing entry at the address the battery moved to."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {}
        if user_input is not None:
            user_input = {key: user_input[key] for key in (CONF_HOST, CONF_PORT, CONF_UNIT_ID)}
            device, errors, description_placeholders = await self._async_validate(
                {**user_input, CONF_READ_ONLY: entry.data.get(CONF_READ_ONLY, False)}
            )
            if device is not None:
                await self.async_set_unique_id(device.serial_number)
                # Another serial is a different battery, not a moved one.
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                ENDPOINT_SCHEMA, user_input or entry.data
            ),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def _async_validate(
        self, data: dict[str, Any]
    ) -> tuple[VitaPower | None, dict[str, str], dict[str, str]]:
        """Probe the battery, returning it or the errors to show instead."""
        try:
            device = await _async_probe(self.hass, data)
        except NotAVitaPowerError:
            return None, {"base": "not_a_vitapower"}, {}
        except (ModbusError, HomeAssistantError, OSError, ValueError) as err:
            return None, {"base": "cannot_connect"}, {"error": str(err)}
        return device, {}, {}
