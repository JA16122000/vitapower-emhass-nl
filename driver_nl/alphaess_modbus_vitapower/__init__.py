# Modified for VitaPower EMHASS: verify two neutral dispatch readings before startup. See WIJZIGINGEN.txt.
"""VitaPower local control. Existing HA configuration and one managed link."""
from datetime import timedelta
from homeassistant.components.modbus import async_get_unit
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.exceptions import HomeAssistantError
from modbus_connection import ModbusTcpParams

from .const import CONF_READ_ONLY, CONF_UNIT_ID, SCAN_INTERVAL, SETTINGS_SCAN_INTERVAL
from .coordinator import VitaPowerDataUpdateCoordinator, VitaPowerRuntimeData
from .managed import ManagedBus
from .passive import ReadOnlyBus
from .control import VitaPowerController
from homeassistant.exceptions import ConfigEntryNotReady
from .vendor.alphaess_modbus_vitapower import VitaPower

SENSOR_PLATFORMS = (Platform.SENSOR, Platform.BINARY_SENSOR)
PLATFORMS = (*SENSOR_PLATFORMS, Platform.NUMBER, Platform.SELECT)


async def async_setup_entry(hass, entry):
    """Attach a passive reader or require two neutral checks before control."""
    if getattr(entry, "runtime_data", None) is not None:
        raise HomeAssistantError("VitaPower already attached")
    serial = entry.unique_id
    host = entry.data.get(CONF_HOST)
    port = entry.data.get(CONF_PORT)
    unit_id = entry.data.get(CONF_UNIT_ID)
    read_only = entry.data.get(CONF_READ_ONLY, False)
    if type(read_only) is not bool:
        raise HomeAssistantError("Invalid VitaPower access mode")
    if (type(serial) is not str or not serial.strip() or serial != serial.strip()
        or type(host) is not str or not host.strip() or host != host.strip()
        or type(port) is not int or not 1 <= port <= 65535
        or type(unit_id) is not int or not 1 <= unit_id <= 247):
        raise HomeAssistantError("Invalid VitaPower identity or Modbus endpoint")
    unit = async_get_unit(hass, entry, ModbusTcpParams(host=host, port=port), unit_id)
    bus = ReadOnlyBus(unit) if read_only else ManagedBus(unit)
    platforms = list(SENSOR_PLATFORMS if read_only else PLATFORMS)
    forwarding = False
    try:
        device = VitaPower(bus, serial_number=serial)
        await device.async_read_identity()
        if device.identity_read_at is None:
            raise ConfigEntryNotReady("Waiting for complete VitaPower identity")
        if device.identity.serial_number != serial:
            raise HomeAssistantError("VitaPower identity could not be verified")
        readings = VitaPowerDataUpdateCoordinator(
            hass, entry, entry.title, device, device.async_update_readings,
            timedelta(seconds=SCAN_INTERVAL), readings=True)
        settings = VitaPowerDataUpdateCoordinator(
            hass, entry, entry.title, device, device.async_update_settings,
            timedelta(seconds=SETTINGS_SCAN_INTERVAL))
        await readings.async_config_entry_first_refresh()
        require_complete(readings, {"battery", "inverter", "dispatch", "system"})
        if not read_only and device.dispatch.active is not False:
            raise ConfigEntryNotReady("Waiting for dispatch to end")
        await settings.async_config_entry_first_refresh()
        require_complete(settings, {"settings"})
        controller = None
        if not read_only:
            # Recheck after settings. Another owner can renew even a zero-watt
            # dispatch in between. Passive readers never need a neutral state.
            final_dispatch = await bus.read_holding_registers(0x0880, 9)
            if final_dispatch[0] != 0:
                raise ConfigEntryNotReady("Waiting for neutral dispatch")
            controller = VitaPowerController(hass, entry, readings)
            bus.controller = controller
        entry.runtime_data = VitaPowerRuntimeData(readings, settings, controller)
        forwarding = True
        await hass.config_entries.async_forward_entry_setups(entry, platforms)
        if controller is not None:
            controller.async_start()
            await controller.async_apply()
        readings.start_polling()
        return True
    except BaseException:
        bus.close()
        try:
            if forwarding:
                await hass.config_entries.async_unload_platforms(entry, platforms)
        finally:
            entry.runtime_data = None
        raise


def require_complete(coordinator, components):
    report = coordinator.data
    if (not coordinator.last_update_success or report is None or report.failed
        or not components.issubset(report.updated)
        or not components.issubset(report.captured_s)):
        raise ConfigEntryNotReady("Incomplete first VitaPower reading")


async def async_unload_entry(hass, entry):
    state = getattr(entry, "runtime_data", None)
    if state is None:
        return True
    await state.readings.stop_polling()
    platforms = SENSOR_PLATFORMS
    if state.controller is not None:
        await state.controller.async_shutdown()
        platforms = PLATFORMS
    if not await hass.config_entries.async_unload_platforms(entry, list(platforms)):
        return False
    state.readings.device.modbus_unit.close()
    entry.runtime_data = None
    return True
