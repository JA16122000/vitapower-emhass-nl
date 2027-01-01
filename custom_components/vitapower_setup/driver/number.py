# Embedded under vitapower_setup, December 2026. See WIJZIGINGEN.txt.
# Modified for VitaPower EMHASS: guarded startup and expiring dispatch. See WIJZIGINGEN.txt.
"""Support for the AlphaESS VitaPower power setpoint."""

from dataclasses import dataclass
from typing import override

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DRIVER_VERSION, MAX_CHARGE_W, MODE_AUTO
from .limits import start_readings_until
from .coordinator import VitaPowerConfigEntry, VitaPowerRuntimeData
from .entity import VitaPowerEntity, VitaPowerEntityDescription
from .vendor.protocol import MAX_DISPATCH_POWER

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class VitaPowerNumberDescription(VitaPowerEntityDescription, NumberEntityDescription):
    """Describe a VitaPower number."""


SETPOINT_DESCRIPTION = VitaPowerNumberDescription(
    key="power_setpoint",
    translation_key="power_setpoint",
    component="dispatch",
    native_min_value=-MAX_DISPATCH_POWER,
    native_max_value=MAX_CHARGE_W,
    native_step=1,
    native_unit_of_measurement=UnitOfPower.WATT,
    device_class=NumberDeviceClass.POWER,
    mode=NumberMode.BOX,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VitaPowerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the VitaPower number platform."""
    async_add_entities(
        [VitaPowerSetpointNumber(entry.runtime_data["driver"], SETPOINT_DESCRIPTION)]
    )


class VitaPowerSetpointNumber(VitaPowerEntity, RestoreNumber):
    """The power the battery should charge (+) or discharge (-) at.

    Followed while the control mode is on.
    """

    entity_description: VitaPowerNumberDescription
    # A moving cache deadline is useful only to live automation.
    _unrecorded_attributes = frozenset({"start_readings_until"})

    def __init__(
        self,
        runtime_data: VitaPowerRuntimeData,
        entity_description: VitaPowerNumberDescription,
    ) -> None:
        """Initialize the entity."""
        super().__init__(runtime_data, entity_description)
        self._controller = runtime_data.controller

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._controller.async_add_listener(self.async_write_ha_state)
        )

    @property
    @override
    def extra_state_attributes(self):
        """Expose which driver is running, including after a component update."""
        attributes = dict(super().extra_state_attributes or {})
        attributes["opstartbeveiliging"] = getattr(self._controller, "boot_guard_version", 0)
        attributes["afsluitbeveiliging"] = getattr(self._controller, "shutdown_guard_version", 0)
        attributes["nom_supported"] = True
        attributes["house_dispatch"] = self._controller.device.modbus_unit.house_dispatch()
        attributes.update(driver=f"VitaPower NL {DRIVER_VERSION}", bron_grenzen="lokaal", app_grenzen="onbekend")
        hold = self._controller.zero_handoff
        if hold and hold.matches(self._controller, self._controller.device.dispatch_command):
            attributes["zero_restart_until"] = hold.issued + hold.command.duration
            attributes["zero_restart_phase"] = "prepared" if hold.outgoing else "observed"
        if self._controller.mode == MODE_AUTO:
            attributes["start_readings_until"] = start_readings_until(self._controller)
        # One attribute change per observed loss, not per periodic renewal.
        trace = self._controller.device.modbus_unit.dispatch_trace
        if trace.last_charge_end is not None:
            attributes["last_charge_end"] = trace.last_charge_end.copy()
        return attributes

    @property
    @override
    def native_value(self) -> float:
        return self._controller.setpoint

    @override
    async def async_set_native_value(self, value: float) -> None:
        await self._controller.async_set_setpoint(round(value))
