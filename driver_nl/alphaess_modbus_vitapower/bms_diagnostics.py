"""VitaPower BMS diagnostics. All values derive from one cached battery block."""

from __future__ import annotations

from math import isfinite
from typing import Any

# Data plausibility filters for this prototype, never BMS or controller limits.
LOCATIONS = ("min_cell_voltage", "max_cell_voltage",
             "min_cell_temperature", "max_cell_temperature")
KEYS = (
    "max_charge_voltage", "min_discharge_voltage", "bms_version_raw",
    "module_count", "cell_spread_mv", "cell_temperature_spread",
    *(f"{name}_location" for name in LOCATIONS),
    "battery_status_raw", "relay_status_raw", "warning_mask", "fault_mask",
)


def _numeric(x: Any, low: float, high: float) -> bool:
    return (type(x) in (int, float) and low <= x <= high and isfinite(x))


def _word(x: Any, low: int = 0, high: int = 65534) -> int | None:
    return x if type(x) is int and low <= x <= high else None


def _pair(low: Any, high: Any, floor: float, ceiling: float) -> bool:
    return (_numeric(low, floor, ceiling) and _numeric(high, floor, ceiling)
            and low <= high)


def diagnostic(battery: Any, key: str) -> float | str | int | None:
    """Read a single value. Missing and inconsistent readings stay unknown."""
    def get(name: str) -> Any:
        return getattr(battery, name, None)

    if key in ("max_charge_voltage", "min_discharge_voltage"):
        low, high = get("min_discharge_voltage"), get("max_charge_voltage")
        if not _pair(low, high, 1, 100) or low == high:
            return None
        return round(get(key), 1)
    if key == "bms_version_raw":
        return _word(get("bms_version"), 1)
    if key == "module_count":
        return _word(get(key), 1, 255)
    if key in ("battery_status_raw", "relay_status_raw"):
        return _word(get("status" if key == "battery_status_raw" else "relay_status"))
    if key in ("warning_mask", "fault_mask"):
        bits = _word(get(key.removesuffix("_mask")), 0, 0xFFFFFFFF)
        return None if bits is None else f"0x{bits:08X}"

    if key not in KEYS:
        raise KeyError(key)
    voltage = key == "cell_spread_mv" or "_voltage_" in key
    stem = "cell_voltage" if voltage else "cell_temperature"
    low, high = get("min_" + stem), get("max_" + stem)
    if not _pair(low, high, *((0.1, 5.0) if voltage else (-80, 150))):
        return None
    if key == "cell_spread_mv":
        return round(high * 1000) - round(low * 1000)
    if key == "cell_temperature_spread":
        return round(high - low, 1)  # K, never apply an absolute °F conversion
    field = key.removesuffix("_location")
    count = _word(get("module_count"), 1, 255)
    if count is None:
        return None
    pack = _word(get(field + "_pack"), 1, count)
    index = _word(get(field + "_cell"), 1, 255)
    if pack is None or index is None:
        return None
    return f"{pack} / {index}"
