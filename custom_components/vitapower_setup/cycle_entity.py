"""An opt-in observation of two native readings from a single VitaPower."""

from copy import copy
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
try:
    from homeassistant.helpers.event import async_track_state_report_event
except ImportError:
    async_track_state_report_event = None
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, DRIVER
from .cycle import (
    FAST_AC_GAP_S, MAX_GAP_S, MAX_W, READY_AC_GAP_S, READY_DRIFT_W, READY_STANDBY_W,
    CycleMeter, restored_interruption, restored_result,
)
from .observations import instant, reading, usable


def sources(registry, entry):
    """Use a selected pair only. Never infer a battery from its display name."""
    config = getattr(entry, "runtime_data", None) or {}
    options = entry.data.get("observations", {})
    if not isinstance(options, dict) or options.get("reverse_battery"):
        return None
    ids = (options.get("battery"), options.get("soc"))
    if not any(ids):
        meters = config.get("meters", {})
        if not isinstance(meters, dict):
            return None
        rows = (meters.get("battery"), meters.get("soc"))
        if any(not isinstance(m, dict) or m.get("polarity", 1) != 1 for m in rows):
            return None
        ids = tuple(m.get("entity") for m in rows)
    if not all(isinstance(eid, str) and eid.startswith("sensor.") for eid in ids):
        return None
    power, soc = (registry.async_get(eid) for eid in ids)
    if any(not row or row.platform != DRIVER or row.disabled_by or not row.device_id
           or not row.config_entry_id or not isinstance(row.unique_id, str)
           for row in (power, soc)):
        return None
    serial = power.unique_id.removesuffix("_ac_power")
    if (not serial or power.unique_id != serial + "_ac_power"
            or soc.unique_id != serial + "_state_of_charge"
            or power.config_entry_id != soc.config_entry_id or power.device_id != soc.device_id):
        return None
    return ids, power.config_entry_id, power.device_id


@dataclass(frozen=True)
class Sample:
    ac_at: float
    soc_at: float
    watts: float
    pct: float
    fast: bool

    def standby(self):
        return self.fast and self.pct >= 99 and -READY_STANDBY_W <= self.watts <= 0

    def failure(self, previous, *, ready=False):
        """Validate continuity before deciding whether this is a new AC interval."""
        if previous:
            if previous.fast != self.fast:
                return "cadence_changed", None
            ac_gap = self.ac_at - previous.ac_at
            soc_gap = self.soc_at - previous.soc_at
            if ac_gap < 0 or soc_gap < 0:
                return "time_reversed", None
            # A delayed report may preserve arming only. A change of SoC,
            # discharge, active charging or any ongoing integral is excluded.
            idle_pair = (ready and previous.standby() and self.standby()
                         and previous.pct == self.pct
                         and abs(self.watts - previous.watts) <= READY_DRIFT_W)
            limit = FAST_AC_GAP_S if self.fast else MAX_GAP_S
            if ac_gap > (READY_AC_GAP_S if idle_pair else limit):
                return "ac_gap", ac_gap
            if soc_gap > MAX_GAP_S:
                return "soc_gap", soc_gap
            if ((ac_gap == 0 and self.watts != previous.watts)
                    or (soc_gap == 0 and self.pct != previous.pct)):
                return "inconsistent_report", None
            if self.fast and ac_gap == 0:
                # The NL driver sends AC before the slow groups. Even if the SOC
                # arrives >1 s later it belongs with the NEXT AC. Do not consume
                # this SOC or extend the lifetime of the already integrated AC.
                return None
            if not self.fast and min(ac_gap, soc_gap) == 0 and self != previous:
                return "unpaired_report", None
        skew = self.ac_at - self.soc_at
        if not -1 <= skew <= (6 if self.fast else 1):
            return "report_skew", abs(skew)
        return None


@dataclass
class LiveCycle:
    """In-process only. A disk snapshot cannot establish uninterrupted readings."""
    source: tuple
    sample: Sample
    meter: CycleMeter
    status_since: float


@dataclass
class LastCycle(ExtraStoredData):
    driver: str
    device: str
    result: dict | None
    interrupted: dict | None = None
    live: LiveCycle | None = None

    def as_dict(self):
        # Keep compatibility with completed results from earlier versions. Only
        # measured totals survive serialization, never live integration state.
        return {"version": 1, "driver": self.driver, "device": self.device, "result": self.result,
                "interrupted": self.interrupted,
                "pending": self.live.meter.partial("restart") if self.live else None}


class CycleEfficiency(SensorEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "ac_cycle_efficiency"
    _attr_native_unit_of_measurement = "%"
    _attr_suggested_display_precision = 1
    _attr_entity_registry_enabled_default = False
    _attr_should_poll = False
    _attr_icon = "mdi:battery-sync-outline"

    def __init__(self, entry, source):
        self._entry = entry
        self._source = source
        self._meter = CycleMeter()
        self._seen = None
        self._reported = None
        self._status_since = None
        self._last_gap = None
        self._pending_idle_gap = False
        self._last_idle_gap = None
        self._attr_unique_id = f"{entry.entry_id}_ac_cycle_efficiency"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id + "_observations")},
                                            name="VitaPower metingen en advies")

    @property
    def native_value(self):
        return self._meter.last["efficiency_pct"] if self._meter.last else None

    @property
    def extra_state_attributes(self):
        attrs = {"status": self._meter.status if self._seen else "source_unavailable",
                 "status_since": self._status_since, **(self._meter.last or {})}
        if self._last_gap:
            attrs["last_gap"] = self._last_gap
        if self._pending_idle_gap:
            attrs["pending_idle_gap_since"] = self._seen.ac_at
        if self._last_idle_gap:
            attrs["last_idle_gap"] = self._last_idle_gap
        if self._meter.interrupted:
            attrs["interrupted_cycle"] = self._meter.interrupted
        return attrs

    @property
    def extra_restore_state_data(self):
        live = None
        if self._seen and not self._pending_idle_gap and self._meter.status in (
                "ready", "measuring", "confirming_full"):
            # CycleMeter holds numbers, a tuple and immutable-by-convention
            # summaries. Freeze the accumulator independently of future feeds.
            live = LiveCycle(self._source, self._seen, copy(self._meter), self._status_since)
        if self._meter.last or self._meter.interrupted or live:
            return LastCycle(*self._source[1:], self._meter.last, self._meter.interrupted, live)
        return None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        previous = extra.as_dict() if extra else None
        self.async_on_remove(async_track_state_change_event(self.hass, self._source[0], self._changed))
        # Unchanged native AC receipts can be missed by a one-second clock.
        # Observe only this AC entity. The regular clock remains the gap watchdog.
        if async_track_state_report_event is not None:
            self.async_on_remove(async_track_state_report_event(
                self.hass, self._source[0][0], self._reported_ac))
        self.async_on_remove(async_track_time_interval(self.hass, self._refresh, timedelta(seconds=1)))
        self._sample()
        now = self._status_since = dt_util.utcnow().timestamp()
        if (isinstance(previous, dict) and previous.get("version") == 1
                and (previous.get("driver"), previous.get("device")) == self._source[1:]):
            # Only an in-memory entity reload with both original, still fresh
            # reports can prove that no reading was missed. Never integrate
            # from restored HA sensor values or across a Core restart.
            live = extra.live if isinstance(extra, LastCycle) else None
            if live and live.source == self._source and self._seen and self._seen == live.sample:
                self._meter = copy(live.meter)
                self._status_since = live.status_since
            elif partial := restored_interruption(previous.get("pending"), now):
                self._meter.interrupted = {**partial, "reason": "reload_gap" if live else "restart"}
            if not self._meter.interrupted:
                self._meter.interrupted = restored_interruption(previous.get("interrupted"), now)
            self._meter.last = restored_result(previous.get("result"), now)
        self._reported = self.extra_state_attributes

    @callback
    def _changed(self, event):
        state = event.data.get("new_state")
        if not usable(state):
            self._gap("source_unavailable")
            self._publish()
        elif event.data.get("entity_id") == self._source[0][0] and (
                state.attributes.get("vitapower_cadence") == "ac900_soc4500"):
            self._sample()
            self._publish()

    @callback
    def _reported_ac(self, event):
        if event.data.get("entity_id") != self._source[0][0]:
            return
        # Read the actual current state, with its own last_reported only.
        # _sample validates identity, monotonicity, duplicate stamps and age.
        power = self.hass.states.get(self._source[0][0])
        if power and power.attributes.get("vitapower_cadence") == "ac900_soc4500":
            self._sample()
            self._publish()

    @callback
    def _refresh(self, _):
        self._sample()
        self._publish()

    def _publish(self):
        attrs = self.extra_state_attributes
        if not self._reported or self._reported["status"] != attrs["status"]:
            attrs["status_since"] = self._status_since = dt_util.utcnow().timestamp()
        if self._reported != attrs:
            self._reported = attrs
            self.async_write_ha_state()

    def _gap(self, reason, seconds=None):
        # One diagnostic per outage, no moving age or per-second Recorder writes.
        if self._seen or not self._last_gap:
            self._last_gap = {"at": dt_util.utcnow().timestamp(), "reason": reason}
            if seconds is not None:
                self._last_gap["seconds"] = round(seconds, 3)
        self._seen = None
        self._pending_idle_gap = False
        self._meter.gap(reason)

    def _sample(self):
        if sources(er.async_get(self.hass), self._entry) != self._source:
            self._gap("source_changed")
            return
        power, soc = (self.hass.states.get(eid) for eid in self._source[0])
        if not usable(power) or not usable(soc):
            self._gap("source_unavailable")
            return
        now = dt_util.utcnow().timestamp()
        fast = power.attributes.get("vitapower_cadence") == "ac900_soc4500"
        ac_at, soc_at = instant(power.last_reported), instant(soc.last_reported)
        ac_limit = FAST_AC_GAP_S if fast else MAX_GAP_S
        ready = self._meter.status == "ready"
        # The timer may see the old AC before the next report arrives. Only
        # wait on an already accepted standby reading, never on a stale new one.
        if (ready and fast and self._seen and self._seen.standby() and ac_at == self._seen.ac_at
                and power.attributes.get("source_reported_ts", ac_at) == ac_at):
            ac_limit = READY_AC_GAP_S
        for name, stamp, limit in (("ac", ac_at, ac_limit), ("soc", soc_at, MAX_GAP_S)):
            if stamp is None or stamp > now:
                self._gap("invalid_timestamp")
                return
            if now - stamp > limit:
                self._gap(name + "_gap", now - stamp)
                return
        watts, pct = reading(power, "power", now, ac_limit), reading(soc, "percent", now, MAX_GAP_S)
        if watts is None or abs(watts) > MAX_W or pct is None:
            self._gap("invalid_soc" if pct is None else "invalid_ac")
            return
        sample = Sample(ac_at, soc_at, watts, pct, fast)
        if failure := sample.failure(self._seen, ready=ready):
            self._gap(*failure)
            return
        if self._seen and ac_at == self._seen.ac_at:
            if fast and now - ac_at > FAST_AC_GAP_S:
                if pct != self._seen.pct:
                    self._gap("ac_gap", now - ac_at)
                    return
                self._pending_idle_gap = True
            return
        self._pending_idle_gap = False
        if self._seen and fast and ac_at - self._seen.ac_at > FAST_AC_GAP_S:
            self._last_idle_gap = {
                "at": ac_at, "seconds": round(ac_at - self._seen.ac_at, 3),
                "before_w": self._seen.watts, "after_w": watts, "soc_pct": pct,
            }
        fresh_soc = not self._seen or soc_at > self._seen.soc_at
        self._seen = sample
        self._meter.feed(ac_at, watts, pct, fresh_soc=fresh_soc)


def setup_cycle(hass, entry, add):
    source = sources(er.async_get(hass), entry)
    if source is not None:
        add([CycleEfficiency(entry, source)])
