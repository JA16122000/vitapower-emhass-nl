"""Passive value checks and optional diagnostics from the current cache only.

All bounds below apply to presentation. No request, authority or device setting
depends on them. The DC sign follows the battery register, positive on discharge.
"""
from __future__ import annotations

import re
from typing import Any

EXTRA_COMPONENTS = {
    "inverter_work_mode": "inverter",
    "dispatch_mode_raw": "dispatch",
    "inverter_fault_mask": "inverter",
    "system_fault_mask": "system",
    "inverter_version_0640": "identity",
    "inverter_version_0645": "identity",
    "ems_version_core": "identity",
    "dc_vi_power": "battery",
    "dc_vi_delta": "battery",
    "dc_power_direction": "battery",
    "dc_time_to_limit": "battery",
}
WORK_MODES = (
    "waiting", "online", "ups", "bypass", "fault", "dc", "self_test",
    "checking", "update_master", "update_slave", "update_arm",
)
DIRECTIONS = ("charging", "idle", "discharging")
_PERCENTAGES = frozenset((
    "state_of_charge", "state_of_health", "dispatch_soc_target",
    "discharge_cutoff_soc", "charge_cutoff_soc", "max_feed_in", "efficiency",
))
_RANGES = {
    "battery_voltage": (1, 100),
    "battery_current": (-300, 300),
    "battery_power": (-10_000, 10_000),
    "capacity": (0.1, 100),
    "min_cell_voltage": (0.1, 5.0),
    "max_cell_voltage": (0.1, 5.0),
    "min_cell_temperature": (-80, 150),
    "max_cell_temperature": (-80, 150),
    "max_charge_power": (0, 65534),
    "max_discharge_power": (0, 65534),
    "max_charge_current": (0, 6553.4),
    "max_discharge_current": (0, 6553.4),
    "ac_power": (-10_000, 10_000),
    "ac_current": (-300, 300),
    "grid_voltage": (0, 500),
    "grid_frequency": (0, 100),
    "inverter_temperature": (-80, 150),
    "dispatch_power": (-10_000, 10_000),
    "dispatch_duration": (0, 0xFFFF_FFFE),
}
for key in _PERCENTAGES:
    _RANGES[key] = (0, 100)
for key in ("energy_charged", "energy_discharged", "energy_charged_from_grid"):
    _RANGES[key] = (0, 0xFFFF_FFFF / 10)


def _number(value: Any, low: float, high: float) -> bool:
    # Finite limits reject +/-inf and NaN without converting oversized integers.
    return type(value) in (float, int) and low <= value <= high


def _uint(value: Any, ceiling: int = 65534) -> bool:
    return type(value) is int and 0 <= value <= ceiling


def checked(key: str, value: Any) -> float | int | str | None:
    """Validate original b37 numeric channels; extras have their own validators."""
    if key in _RANGES and not _number(value, *_RANGES[key]):
        return None
    return value


def _version(value: Any) -> str | None:
    # A serial number or arbitrary identification text must never be published.
    if type(value) is str and re.fullmatch(r"[vV]?[0-9]{1,3}(?:\.[0-9]{1,4}){1,3}", value):
        return value
    return None


def efficiency(device: Any) -> float | None:
    """Device conversion efficiency, never a complete cycle measurement."""
    ac = getattr(device.inverter, "ac_power", None)
    dc = getattr(device.battery, "dc_power", None)
    if not checked("ac_power", ac) or not checked("battery_power", dc):
        return None
    return checked("efficiency", getattr(device, "efficiency", None))


def estimate_minutes(battery: Any, limits: object) -> float | None:
    """Constant DC power, nominal capacity and explicit display limits in percent."""
    if type(limits) is not tuple or len(limits) != 2:
        return None
    lower, upper = limits
    soc = getattr(battery, "soc", None)
    capacity = getattr(battery, "capacity", None)
    power = getattr(battery, "dc_power", None)
    if (not all(_number(value, 0, 100) for value in (soc, lower, upper))
            or lower >= upper or not _number(capacity, 0.1, 100)
            or type(power) is not int or not 50 <= abs(power) <= 10_000):
        return None
    distance = soc - lower if power > 0 else upper - soc
    if distance < 0:
        return None
    return 10 * capacity * distance * 60 / abs(power)


def read_extra(device: Any, key: str, limits: object = None) -> float | int | str | None:
    """Use only materialized fields, without reading unrelated identifiers."""
    component = getattr(device, EXTRA_COMPONENTS[key], None)
    if component is None:
        return None
    if key == "inverter_work_mode":
        mode = getattr(component, "work_mode", None)
        return WORK_MODES[mode] if _uint(mode, len(WORK_MODES) - 1) else None
    if key == "dispatch_mode_raw":
        mode = getattr(component, "mode", None)
        return mode if _uint(mode) else None
    if key in ("inverter_fault_mask", "system_fault_mask"):
        mask = getattr(component, "fault", None)
        return f"0x{mask:08X}" if _uint(mask, 0xFFFF_FFFF) else None
    if key == "inverter_version_0640":
        return _version(getattr(component, "firmware_inverter", None))
    if key == "inverter_version_0645":
        # Name by address. The module role of this field is not confirmed.
        return _version(getattr(component, "firmware_arm", None))
    if key == "ems_version_core":
        parts = tuple(getattr(component, "_ems_" + sub, None) for sub in ("major", "minor", "patch"))
        if all(_uint(value) for value in parts) and any(parts):
            return ".".join(map(str, parts))
        return None

    power = getattr(component, "dc_power", None)
    if key == "dc_power_direction":
        if type(power) is not int or abs(power) > 10_000:
            return None
        return "idle" if power == 0 else "discharging" if power > 0 else "charging"
    if key == "dc_time_to_limit":
        return estimate_minutes(component, limits)

    voltage = checked("battery_voltage", getattr(component, "voltage", None))
    current = checked("battery_current", getattr(component, "current", None))
    if voltage is None or current is None:
        return None
    calculated = round(voltage * current, 2)
    if key == "dc_vi_power":
        return calculated
    if key == "dc_vi_delta" and checked("battery_power", power) is not None:
        return round(calculated - power, 2)
    return None
