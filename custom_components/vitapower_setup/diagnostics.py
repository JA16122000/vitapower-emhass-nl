"""Expose the integrated driver and the timing of automatic peak support."""

from .driver.diagnostics import async_get_config_entry_diagnostics as _driver_diagnostics


async def async_get_config_entry_diagnostics(hass, entry):
    report = await _driver_diagnostics(hass, entry)
    panel = (getattr(entry, "runtime_data", None) or {}).get("restart_panel")
    timing = getattr(panel, "peak_timing", None)
    if timing is not None:
        report["peak_timing"] = timing.summary()
    return report
