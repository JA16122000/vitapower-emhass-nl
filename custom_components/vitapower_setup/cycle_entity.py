"""An opt-in observation of two native readings from a single VitaPower."""

from dataclasses import dataclass
from datetime import timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, DRIVER
from .cycle import MAX_GAP_S, CycleMeter, restored_result
from .observations import instant, reading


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


@dataclass
class LastCycle(ExtraStoredData):
    driver: str
    device: str
    result: dict

    def as_dict(self):
        return {"version": 1, "driver": self.driver, "device": self.device, "result": self.result}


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
        self._fast = None
        self._attr_unique_id = f"{entry.entry_id}_ac_cycle_efficiency"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id + "_observations")},
                                            name="VitaPower metingen en advies")

    @property
    def native_value(self):
        return self._meter.last["efficiency_pct"] if self._meter.last else None

    @property
    def extra_state_attributes(self):
        return {"status": self._meter.status if self._seen else "source_unavailable",
                **(self._meter.last or {})}

    @property
    def extra_restore_state_data(self):
        if self._meter.last:
            return LastCycle(*self._source[1:], self._meter.last)
        return None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        previous = extra.as_dict() if extra else None
        if (isinstance(previous, dict) and previous.get("version") == 1
                and (previous.get("driver"), previous.get("device")) == self._source[1:]):
            self._meter.last = restored_result(previous.get("result"), dt_util.utcnow().timestamp())
        self.async_on_remove(async_track_state_change_event(self.hass, self._source[0], self._changed))
        # last_reported advances on unchanged readings without a state_changed event.
        self.async_on_remove(async_track_time_interval(self.hass, self._refresh, timedelta(seconds=1)))
        self._sample()
        self._reported = self.extra_state_attributes

    @callback
    def _changed(self, event):
        state = event.data.get("new_state")
        if not state or state.state in ("unknown", "unavailable") or state.attributes.get("restored"):
            self._gap()
            self._publish()
        elif event.data.get("entity_id") == self._source[0][0] and (
                state.attributes.get("vitapower_cadence") == "ac900_soc4500"):
            self._sample()
            self._publish()

    @callback
    def _refresh(self, _):
        self._sample()
        self._publish()

    def _publish(self):
        attrs = self.extra_state_attributes
        if self._reported != attrs:
            self._reported = attrs
            self.async_write_ha_state()

    def _gap(self):
        self._seen = None
        self._meter.gap()

    def _sample(self):
        if sources(er.async_get(self.hass), self._entry) != self._source:
            self._gap()
            return
        power, soc = (self.hass.states.get(eid) for eid in self._source[0])
        now = dt_util.utcnow().timestamp()
        watts, pct = reading(power, "power", now, MAX_GAP_S), reading(soc, "percent", now, MAX_GAP_S)
        if watts is None or pct is None or abs(watts) > 4500:
            self._gap()
            return
        pair = (instant(power.last_reported), instant(soc.last_reported))
        # Fast AC reports only update the inverter. Reuse the most recent
        # SOC within one complete polling cycle, never as a fresh endpoint.
        fast = power.attributes.get("vitapower_cadence") == "ac900_soc4500"
        if self._fast != fast:
            self._gap()
            self._fast = fast
        if (None in pair or not all(0 <= now - ts <= MAX_GAP_S for ts in pair)
                or (fast and (now - pair[0] > 3 or not -1 <= pair[0] - pair[1] <= 6))
                or (not fast and abs(pair[0] - pair[1]) > 1)):
            self._gap()
            return
        if pair == self._seen:
            return
        if self._seen:
            ac_gap, soc_gap = (a - b for a, b in zip(pair, self._seen))
            if (ac_gap < 0 or soc_gap < 0 or soc_gap > MAX_GAP_S
                    or (fast and ac_gap > 3) or (not fast and min(ac_gap, soc_gap) == 0)):
                self._gap()
                return
            if ac_gap == 0:
                return
        fresh_soc = not self._seen or pair[1] > self._seen[1]
        self._seen = pair
        self._meter.feed(pair[0], watts, pct, fresh_soc=fresh_soc)


def setup_cycle(hass, entry, add):
    source = sources(er.async_get(hass), entry)
    if source is not None:
        add([CycleEfficiency(entry, source)])
