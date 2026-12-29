"""Cache-only interpretations for the VitaPower NL diagnostic sensors.

Register layout compared with onsmam 0.6.0 (ed02cdc). These provisional
interpretations are never used to grant permission, stop, resume or calibrate.
"""

from __future__ import annotations

import re

from .bms_diagnostics import diagnostic
from .register_codes import CODES, EXTRA_MASKS, mask_attributes, valid_mask
from .sensors_extra import _version, read_extra

STATES = {
    "charge_state": ("disabled", "enabled", "forced"),
    "discharge_state": ("disabled", "enabled"),
    "relay_charge": ("open", "closed"),
    "relay_discharge": ("open", "closed"),
    "soc_calibration_shadow": ("zero", "nonzero"),
}
PRIMARY = {
    "charge_state": 0x0103, "discharge_state": 0x0103,
    "relay_charge": 0x0104, "relay_discharge": 0x0104,
    "bms_firmware": 0x0115,
}
OPTIONAL = {
    "lmu_version": 0x0116, "iso_version": 0x0117,
    "soc_calibration": 0x012F, "soc_calibration_shadow": 0x012F,
    "backup_voltage": 0x040E, "backup_current": 0x0411, "backup_power": 0x041A,
    "inverter_warning_1": 0x0436, "inverter_warning_2": 0x0438,
    "inverter_fault_2": 0x043C, "reactive_power": 0x0445, "apparent_power": 0x0446,
    "inverter_extended_fault_1": 0x044B, "inverter_extended_fault_2": 0x044D,
    "arm_firmware": 0x0654, "inverter_serial": 0x064A, "wifi_serial": 0x0753,
    "ems_firmware_full": 0x074F,
}
MODULES = {f"module_{i + 1}_serial": 0x02E0 + 16 * i for i in range(12)}
ADDRESSES = {**PRIMARY, **OPTIONAL, **MODULES}
INVERTER = frozenset(key for key, address in OPTIONAL.items() if 0x0400 <= address < 0x0500)
_MEASUREMENTS = {
    "backup_voltage": (0, 500), "backup_current": (-300, 300),
    "backup_power": (0, 10000), "reactive_power": (-10000, 10000),
    "apparent_power": (-10000, 10000),
}


def register_keys(readings):
    """Create optional entities only for the supported coordinator, even when disabled."""
    yield from PRIMARY
    if getattr(readings, "extra_registers", None) is None:
        return
    yield from OPTIONAL
    count = diagnostic(readings.device.battery, "module_count")
    if count is not None and count <= len(MODULES):
        yield from tuple(MODULES)[:count]


def _firmware(raw):
    if type(raw) is int and 0 < raw < 0xFFFF:
        return f"V{raw // 100}.{raw % 100:02d}"
    return None


def _primary(battery, key):
    if key == "bms_firmware":
        return _firmware(diagnostic(battery, "bms_version_raw"))
    if key in ("charge_state", "discharge_state"):
        status = diagnostic(battery, "battery_status_raw")
        if status is None:
            return None
        byte = status >> 8 if key == "charge_state" else status & 0xFF
        return STATES[key][byte] if byte < len(STATES[key]) else None
    relay = diagnostic(battery, "relay_status_raw")
    if relay is None or relay > 3:
        return None
    bit = 2 if key == "relay_charge" else 1
    return "closed" if relay & bit else "open"


def _cached(readings, key):
    cache = getattr(readings, "extra_registers", None)
    return cache.value(key) if cache is not None and cache.enabled else None


def extra_masks(readings, group):
    return {key: _cached(readings, key) for key in EXTRA_MASKS[group]}


def register_value(readings, key):
    """Preserve 0 versus unavailable. Never accept a raw serial from the cache."""
    if key in PRIMARY:
        return _primary(readings.device.battery, key)
    if key not in ADDRESSES:
        return None
    if key in ("soc_calibration", "soc_calibration_shadow"):
        raw = _cached(readings, "soc_calibration")
        if type(raw) is not int or not 0 <= raw < 0xFFFF:
            return None
        if key == "soc_calibration":
            return raw
        return "nonzero" if raw else "zero"
    if key == "ems_firmware_full":
        # The original identity block contains the first four characters.
        # Do not join a suffix with a different base or use it for control.
        suffix = _cached(readings, "ems_suffix")
        first = getattr(readings.device.identity, "_ems_suffix", None)
        core = read_extra(readings.device, "ems_version_core")
        if (core and type(suffix) is str and re.fullmatch(r"[A-Za-z0-9]{1,8}", suffix)
                and suffix[:4] == first):
            return f"{core}-{suffix}"
        return None
    raw = _cached(readings, key)
    if key in ("lmu_version", "iso_version"):
        return _firmware(raw)
    if key == "arm_firmware":
        return raw if _version(raw) and re.search("[1-9]", raw) else None
    if key.endswith("_serial"):
        if key in MODULES:
            count = diagnostic(readings.device.battery, "module_count")
            if count is None or count > 12 or count < int(key.split("_")[1]):
                return None
        return raw if type(raw) is str and re.fullmatch(r"\*{4}[A-Za-z0-9]{4}", raw) else None
    if key in CODES:
        return f"0x{raw:08X}" if valid_mask(raw) else None
    if key in _MEASUREMENTS:
        low, high = _MEASUREMENTS[key]
        return raw if type(raw) in (int, float) and low <= raw <= high else None
    return None


def register_attributes(readings, key):
    """Expose fixed snapshots, without ticking ages or identification text."""
    if key in CODES:
        if key in OPTIONAL:
            raw = _cached(readings, key)
        elif key in ("warning_mask", "fault_mask"):
            raw = getattr(readings.device.battery, key.removesuffix("_mask"), None)
        else:
            raw = getattr(getattr(readings.device, key.split("_")[0]), "fault", None)
        return mask_attributes({key: raw})
    attrs = {"register": f"0x{ADDRESSES[key]:04X}", "read_only": True}
    if key in ("soc_calibration", "soc_calibration_shadow"):
        attrs.update(raw=register_value(readings, "soc_calibration"), meaning_confirmed=False)
        practice = getattr(readings, "practice", None)
        if key == "soc_calibration_shadow" and practice is not None:
            full = practice.summary().get("full")
            if isinstance(full, dict) and full:
                attrs["last_full"] = {
                    name: {field: row.get(field) for field in (
                        "at", "ac_w", "confirmed_w", "calibration_raw",
                    )}
                    for name, row in full.items() if isinstance(row, dict)
                    and name in ("first_100", "still_charging", "bms_limit_zero", "ha_zero", "ac_quiet")
                }
    elif key in ("lmu_version", "iso_version"):
        attrs["raw"] = _cached(readings, key)
    elif key == "bms_firmware":
        attrs["raw"] = diagnostic(readings.device.battery, "bms_version_raw")
    elif key in STATES:
        field = "relay_status_raw" if key.startswith("relay_") else "battery_status_raw"
        attrs["raw"] = diagnostic(readings.device.battery, field)
    return attrs
