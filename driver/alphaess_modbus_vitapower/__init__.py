# Modified for VitaPower EMHASS: guarded startup and expiring dispatch. See WIJZIGINGEN.txt.
"""Integrate AlphaESS VitaPower batteries into Home Assistant."""

from datetime import timedelta
import logging

from modbus_connection import ModbusTcpParams

from homeassistant.components.modbus import async_get_unit
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import CONF_UNIT_ID, SCAN_INTERVAL, SETTINGS_SCAN_INTERVAL
from .control import VitaPowerController
from .coordinator import (
    VitaPowerConfigEntry,
    VitaPowerDataUpdateCoordinator,
    VitaPowerRuntimeData,
)
from .vendor.alphaess_modbus_vitapower import VitaPower

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: VitaPowerConfigEntry) -> bool:
    """Set up a VitaPower from a config entry."""
    serial = entry.unique_id
    assert serial is not None

    unit = async_get_unit(
        hass,
        entry,
        ModbusTcpParams(host=entry.data[CONF_HOST], port=entry.data[CONF_PORT]),
        entry.data[CONF_UNIT_ID],
    )
    device = VitaPower(unit, serial_number=serial)

    readings = VitaPowerDataUpdateCoordinator(
        hass,
        entry,
        entry.title,
        device,
        device.async_update_readings,
        timedelta(seconds=SCAN_INTERVAL),
    )
    settings = VitaPowerDataUpdateCoordinator(
        hass,
        entry,
        entry.title,
        device,
        device.async_update_settings,
        timedelta(seconds=SETTINGS_SCAN_INTERVAL),
    )
    await readings.async_config_entry_first_refresh()
    await settings.async_config_entry_first_refresh()
    controller = VitaPowerController(hass, entry, readings)
    entry.runtime_data = VitaPowerRuntimeData(readings, settings, controller)

    # The controller drops values restored by HA before it releases the inverter.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    controller.async_start()
    try:
        await controller.async_apply()
    except HomeAssistantError as err:
        _LOGGER.warning("%s: release pending; power commands are blocked: %s", entry.title, err)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VitaPowerConfigEntry) -> bool:
    """Unload a config entry."""
    try:
        await entry.runtime_data.controller.async_shutdown()
    except HomeAssistantError as err:
        # The hardware lease still expires if the inverter is unreachable.
        _LOGGER.warning("%s: release could not be confirmed during unload: %s", entry.title, err)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
