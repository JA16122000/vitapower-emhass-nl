"""Shorten the initial pause only after a verified, single-use planned restart.

No ownership, deadline or physical command is restored here. The ordinary
20-second automation remains armed, including if this optional observer fails.
"""
from datetime import timedelta
import logging
from math import isfinite
from time import monotonic, time

_LOGGER = logging.getLogger(__name__)
_READY = "binary_sensor.vp_control_recovery_ready"
_PAUSED = "input_boolean.vp_control_paused"
_ATTEMPTS = "counter.vp_control_recovery_attempts"
_CHANNELS = tuple("sensor.vp_" + name for name in (
    "grid_power", "voltage", "grid_current", "battery_power", "soc", "confirmed_setpoint"
))
# The driver refreshes AC more often than battery and dispatch telemetry.
_MAX_AGE = (3, 3, 3, 3, 7, 7)
_STABLE = (
    _READY, _PAUSED, "input_boolean.vp_control_enabled", "input_boolean.vp_remote_owned",
    "input_boolean.vp_calibration_hold", "automation.vp_regulate", _ATTEMPTS,
    "input_select.vp_mode", "input_text.vp_plan_session", "input_text.vp_release_session",
    "input_datetime.vp_control_recovery_after",
)


class _Window:
    """One uninterrupted interval, three complete sets on six independent clocks."""

    def __init__(self):
        self.first = self.last = self.seen = None
        self.count = 0

    def observe(self, wall, tick, stamps):
        if (len(stamps) != len(_MAX_AGE)
                or not all(isfinite(s) and 0 <= wall - s <= age
                           for s, age in zip(stamps, _MAX_AGE))
                or max(stamps[:3]) - min(stamps[:3]) > 0.6):
            raise ValueError("incomplete or stale sample")
        if self.first is None:
            self.first = (wall, tick, stamps)
            self.seen = self.last = stamps
            self.count = 1
        else:
            if (not 0 <= tick - self.tick <= 2.5
                    or any(s < prev for s, prev in zip(stamps, self.seen))):
                raise ValueError("sample gap or clock reversal")
            self.seen = stamps
            if all(s > prev for s, prev in zip(stamps, self.last)):
                self.last = stamps
                self.count += 1
        self.tick = tick
        start, started, baseline = self.first
        if abs((wall - start) - (tick - started)) > 0.5 or wall // 900 != start // 900:
            raise ValueError("clock or quarter changed")
        return (self.count >= 3 and tick - started >= 9 and wall - start >= 9
                and all(s - first >= 9 for s, first in zip(self.last, baseline)))


def async_watch_clean_start(hass, entry):
    """Call only for the first boot after a confirmed planned handoff."""
    from homeassistant.core import callback
    from homeassistant.exceptions import HomeAssistantError, TemplateError
    from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
    from homeassistant.helpers.template import Template

    configuration = entry.runtime_data
    hardware = configuration.get("hardware", {})
    profile = configuration.get("confirmed_profile")
    if (configuration.get("restart_verified") is not True
            or not profile or profile != hardware.get("installation_profile")
            or configuration.get("startup_watch_used") or not hardware.get("writer_number")):
        return
    configuration["startup_watch_used"] = True
    configuration["startup_watch"] = "waiting"
    window = _Window()
    deadline = monotonic() + 90
    healthy = Template(
        "{% from 'vitapower_control.jinja' import recovery_healthy %}"
        "{{ (recovery_healthy|as_function)(hw,ts) }}", hass)
    allowed = Template(
        "{% from 'vitapower_control.jinja' import recovery_allowed %}"
        "{{ (recovery_allowed|as_function)(hw,ts,clean_start=true) }}", hass)
    removers = []
    baseline = None

    @callback
    def finish(reason="unloaded"):
        if removers:
            configuration["startup_watch"] = reason
            while removers:
                removers.pop()()

    @callback
    def loss_before_ready(event):
        # Empty entities on first startup are expected. Losing an already
        # available measurement while waiting for the plan is a fault.
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if (old and old.state not in ("unknown", "unavailable") and not old.attributes.get("restored")
                and (new is None or new.state in ("unknown", "unavailable")
                     or new.attributes.get("restored"))):
            finish("interrupted")

    @callback
    def changed(event):
        # Even a sub-second outage or a choice changed back before the next
        # poll invalidates this one-shot opportunity. Never retry a fast start.
        eid = event.data["entity_id"]
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if new is None or new.state in ("unknown", "unavailable") or new.attributes.get("restored"):
            finish("interrupted")
        elif eid in _STABLE and (not old or new.state != old.state):
            finish("changed")
        elif eid not in _CHANNELS and eid not in _STABLE and new.state != "off":
            finish("alarm")

    async def check(_):
        nonlocal baseline
        if not removers:
            return
        now, tick = time(), monotonic()
        if (hass.is_stopping or tick > deadline or entry.runtime_data is not configuration
                or configuration.get("confirmed_profile") != profile
                or configuration.get("restart_verified") is not True):
            finish("expired")
            return
        if not hass.is_running:
            return
        states = hass.states
        ready = states.get(_READY)
        if not ready or ready.state != "on" or ready.attributes.get("restored"):
            if baseline is not None:
                finish("interrupted")
            return
        try:
            if (not states.is_state(_ATTEMPTS, "0")
                    or not states.is_state("input_boolean.vp_calibration_hold", "off")
                    or now - ready.last_changed.timestamp() >= 20
                    or healthy.async_render({"hw": hardware, "ts": now}) is not True):
                finish("not_healthy")
                return
            items = [states.get(eid) for eid in _CHANNELS]
            if any(not item or item.attributes.get("restored") for item in items):
                finish("missing")
                return
            stamps = tuple(float(item.attributes["source_reported_ts"]) for item in items)
            sources = tuple(item.attributes.get("source_entity") for item in items)
            if (not all(isinstance(s, str) and s.startswith("sensor.") for s in sources)
                    or len(set(sources)) != len(sources)):
                finish("missing_source")
                return
            for eid, stamp in zip(sources, stamps):
                source = states.get(eid)
                if (not source or source.attributes.get("restored")
                        or not isfinite(float(source.state))
                        or source.last_reported.timestamp() + .001 < stamp):
                    finish("invalid_source")
                    return
            if baseline is None:
                baseline = sources
                removers.append(async_track_state_change_event(
                    hass, list(sources), loss_before_ready))
                faults = [hardware[k] for k in (
                    "remote_active", "battery_fault", "battery_warning", "inverter_fault", "system_fault")]
                removers.append(async_track_state_change_event(
                    hass, [*_STABLE, *_CHANNELS, *faults], changed))
            if sources != baseline:
                finish("source_changed")
                return
            if not window.observe(now, tick, stamps):
                return
            if allowed.async_render({"hw": hardware, "ts": time()}) is not True:
                finish("veto")
                return
        except (TemplateError, KeyError, ValueError, TypeError, OverflowError, AttributeError):
            finish("fallback")
            return
        # The same final gate as the YAML watchdog just checked session,
        # physical neutrality, pause, consent, live inputs and retry deadline.
        # The normal regulator and driver still check every proposed write.
        finish("qualified")
        try:
            await hass.services.async_call("input_boolean", "turn_off",
                                           {"entity_id": _PAUSED}, blocking=True)
        except HomeAssistantError:
            configuration["startup_watch"] = "fallback"
            return
        configuration["startup_watch"] = "resumed"
        _LOGGER.info("VitaPower hervat na geplande herstart en %s volledige meetsets", window.count)

    removers.append(async_track_state_change_event(
        hass, list(_CHANNELS), loss_before_ready))
    removers.append(async_track_time_interval(hass, check, timedelta(seconds=1)))
    entry.async_on_unload(finish)
