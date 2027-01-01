"""Integrated VitaPower NL local link. Only the parent forwards HA platforms.

Derived from the guarded NL driver. See WIJZIGINGEN.txt and LICENTIE-UPSTREAM.txt.
"""
from collections.abc import Mapping
from datetime import timedelta

from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from modbus_connection import ModbusError, ModbusTcpParams

from .const import SCAN_INTERVAL, SETTINGS_SCAN_INTERVAL
from .guard import CheckedUnit, Link, check_available

__all__ = [
    "async_prepare", "async_probe", "async_setup_sensors", "async_start", "async_stop",
    "check_available", "close", "extra_platforms",
]


def _endpoint(host, port, unit_id, read_only):
    if (not isinstance(host, str) or not 1 <= len(host) <= 253 or not host.isprintable()
            or any(c.isspace() or c in "/\\@?#" for c in host)
            or type(port) is not int or not 1 <= port <= 65535
            or type(unit_id) is not int or not 1 <= unit_id <= 247
            or type(read_only) is not bool):
        raise HomeAssistantError("invalid_endpoint")
    return dict(host=host, port=port, unit_id=unit_id, read_only=read_only)


def _identity(serial):
    if not isinstance(serial, str) or not serial.isprintable() or not serial or serial.strip() != serial:
        raise HomeAssistantError("not_a_vitapower")
    return serial


def _runtime(entry):
    return (getattr(entry, "runtime_data", None) or {}).get("driver")


async def async_probe(hass, host, port=502, unit_id=85, *, read_only=True, entry=None):
    """One user-initiated identification. No control or second connection."""
    from homeassistant.components.modbus import async_get_temporary_unit
    from .passive import ReadOnlyBus
    from .vendor.protocol import NotAVitaPowerError, VitaPower

    requested = _endpoint(host, port, unit_id, read_only)
    check_available(hass, entry)
    previous = (entry.data.get("driver") or {}) if entry is not None else {}
    runtime = _runtime(entry)
    if runtime is not None:
        if any(requested[k] != previous.get(k) for k in ("host", "port", "unit_id")):
            raise HomeAssistantError("driver_conflict")
        device = runtime.readings.device
        serial = _identity(device.identity.serial_number)
        if not runtime.readings.last_update_success or device.serial_number != serial:
            raise HomeAssistantError("cannot_connect")
    else:
        owner = Link.acquire(hass, entry, temporary=True)
        try:
            async with async_get_temporary_unit(
                hass, ModbusTcpParams(host=host, port=port), unit_id
            ) as unit:
                reader = ReadOnlyBus(CheckedUnit(unit, owner))
                try:
                    device = await VitaPower.async_detect(reader)
                    serial = _identity(device.serial_number)
                finally:
                    reader.close()
            owner.check()
        except NotAVitaPowerError:
            raise HomeAssistantError("not_a_vitapower") from None
        except (ModbusError, OSError, ValueError, TimeoutError):
            raise HomeAssistantError("driver_conflict" if owner.blocked else "cannot_connect") from None
        finally:
            owner.release()
    if previous and serial != previous.get("serial"):
        raise HomeAssistantError("identity_mismatch")
    return dict(requested, serial=serial)


def _complete(coordinator, components):
    report = coordinator.data
    if (not coordinator.last_update_success or report is None or report.failed
            or not components.issubset(report.updated)
            or not components.issubset(report.captured_s)):
        raise ConfigEntryNotReady("Incomplete first VitaPower reading")


async def async_prepare(hass, entry):
    """Bind the device to this wizard only. Never start a dispatch on setup."""
    data = entry.data.get("driver")
    if data is None:
        return
    if not isinstance(data, Mapping) or _runtime(entry) is not None:
        raise HomeAssistantError("driver_conflict")
    raw = _endpoint(data.get("host"), data.get("port"), data.get("unit_id"), data.get("read_only"))
    serial = _identity(data.get("serial"))
    read_only = raw["read_only"]
    if not read_only and (entry.data.get("read_only") or entry.data.get("installation_mode") != "guided"):
        raise HomeAssistantError("invalid_endpoint")

    from homeassistant.components.modbus import async_get_unit
    from .coordinator import VitaPowerDataUpdateCoordinator, VitaPowerRuntimeData
    from .passive import ReadOnlyBus
    from .vendor.protocol import VitaPower

    owner = Link.acquire(hass, entry)
    bus = None
    try:
        unit = CheckedUnit(async_get_unit(
            hass, entry, ModbusTcpParams(host=raw["host"], port=raw["port"]), raw["unit_id"]
        ), owner)
        if read_only:
            bus = ReadOnlyBus(unit)
        else:
            from .managed import ManagedBus
            bus = ManagedBus(unit)
        device = VitaPower(bus, serial_number=serial)
        await device.async_read_identity()
        if device.identity_read_at is None:
            raise ConfigEntryNotReady("Waiting for complete VitaPower identity")
        if device.identity.serial_number != serial:
            raise HomeAssistantError("identity_mismatch")
        readings = VitaPowerDataUpdateCoordinator(
            hass, entry, entry.title, device, device.async_update_readings,
            timedelta(seconds=SCAN_INTERVAL), readings=True)
        settings = VitaPowerDataUpdateCoordinator(
            hass, entry, entry.title, device, device.async_update_settings,
            timedelta(seconds=SETTINGS_SCAN_INTERVAL))
        await readings.async_config_entry_first_refresh()
        _complete(readings, {"battery", "inverter", "dispatch", "system"})
        hold = None
        if not read_only:
            from .zero_restart import consume
            hold = await consume(hass, entry, bus, device)
        if not read_only and device.dispatch.active is not False and hold is None:
            from .restart import finish_bridge
            if (device.dispatch.active is not True
                    or not await finish_bridge(hass, entry, bus)):
                raise ConfigEntryNotReady("Waiting for dispatch to end")
            # Refresh all groups after a verified, one-time handoff. The
            # standard second neutral feedback check below remains mandatory.
            await readings.async_refresh()
            _complete(readings, {"battery", "inverter", "dispatch", "system"})
            if device.dispatch.active is not False:
                raise ConfigEntryNotReady("Waiting for dispatch to end")
        await settings.async_config_entry_first_refresh()
        _complete(settings, {"settings"})
        controller = None
        if not read_only:
            # Two neutral readbacks, with the settings read in between.
            dispatch = await bus.read_holding_registers(0x0880, 9)
            if hold is None and dispatch[0] != 0:
                raise ConfigEntryNotReady("Waiting for neutral dispatch")
            from .control import VitaPowerController
            controller = VitaPowerController(hass, entry, readings)
            bus.controller = controller
            if hold is not None:
                from .zero_restart import accept
                try:
                    accept(controller, hold, dispatch)
                except HomeAssistantError as exc:
                    raise ConfigEntryNotReady("Waiting for dispatch to end") from exc
        owner.check()
        entry.runtime_data["driver"] = VitaPowerRuntimeData(readings, settings, controller)
        entry.runtime_data["driver_link"] = owner
    except BaseException:
        if bus is not None:
            bus.close()
        owner.release()
        raise


def extra_platforms(entry):
    runtime = _runtime(entry)
    if runtime is None:
        return []
    platforms = [Platform.BINARY_SENSOR]
    if runtime.controller is not None:
        platforms.extend((Platform.NUMBER, Platform.SELECT))
    return platforms


async def async_setup_sensors(hass, entry, async_add_entities):
    if _runtime(entry) is not None:
        from .sensor import async_setup_entry
        await async_setup_entry(hass, entry, async_add_entities)


async def async_start(entry):
    """Called after all platforms have finished their setup."""
    runtime = _runtime(entry)
    if runtime is not None:
        entry.runtime_data["driver_link"].check()
        if runtime.controller is not None:
            runtime.controller.async_start()
            await runtime.controller.async_apply()
        runtime.readings.start_polling()


async def async_stop(entry):
    runtime = _runtime(entry)
    if runtime is not None:
        await runtime.readings.stop_polling()
        if runtime.controller is not None:
            await runtime.controller.async_shutdown()


def close(entry):
    """Release only this entry's local IO permit. HA owns the physical unit."""
    runtime = _runtime(entry)
    if runtime is not None:
        runtime.readings.device.modbus_unit.close()
        entry.runtime_data.pop("driver")
        entry.runtime_data.pop("driver_link").release()
