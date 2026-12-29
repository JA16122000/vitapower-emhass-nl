"""Nine read-only sensor entities for one virtual advice device."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .observations import BANDS, FIELDS, REASONS, estimated_bands, observations

# Resolve normalized signals through the registry. An unrelated sensor claiming
# their expected entity ID must never silently become the installed package's input.
DEFAULT_SOURCES = {
    "grid": ("template", "vp_bundle_meter_grid_power"),
    "battery": ("template", "vp_bundle_meter_battery_power"),
    "soc": ("template", "vp_bundle_meter_soc"),
    "current": ("template", "vp_bundle_meter_grid_current"),
    "voltage": ("template", "vp_bundle_meter_voltage"),
    "prices": ("template", "vp_release_prices_v1"),
    "plan": ("command_line", "vp_bundle_quarter_plan"),
}
SOURCE_FIELDS = (*DEFAULT_SOURCES, "soh")


class ObservationFeed:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.config = entry.data.get("observations", {})
        self.entities = [ObservationEntity(self, key) for key in FIELDS]
        self.price_revision = None
        self.quarters = []
        self.band = None
        self.values = {}
        self.ids = {}
        self.unsubscribe = None

    def _sources(self):
        registry = er.async_get(self.hass)
        ids = {}
        for key in SOURCE_FIELDS:
            selected = self.config.get(key)
            if selected:
                row = registry.async_get(selected)
                # Embedded meters share the domain with our own virtual advice
                # sensors. Only physical keys on this entry can feed observations.
                serial = self.entry.data.get("driver", {}).get("serial")
                own_meter = (row is not None and serial and row.config_entry_id == self.entry.entry_id
                             and not row.disabled_by and row.domain == "sensor"
                             and row.unique_id in {f"{serial}_{k}" for k in
                                                  ("ac_power", "state_of_charge", "state_of_health")})
                if row is None or row.platform != DOMAIN or own_meter:
                    ids[key] = selected
            elif key in DEFAULT_SOURCES:
                ids[key] = registry.async_get_entity_id("sensor", *DEFAULT_SOURCES[key])
        return ids

    @callback
    def refresh(self, _=None):
        ids = self._sources()
        if self.unsubscribe is None or ids != self.ids:
            self.stop()
            self.ids = ids
            watched = {value for value in ids.values() if value}
            watched.add("input_text.vp_plan_session")
            self.unsubscribe = async_track_state_change_event(self.hass, watched, self.refresh)
        states = {key: self.hass.states.get(entity) for key, entity in ids.items() if entity}
        now = dt_util.utcnow().timestamp()
        session = self.hass.states.get("input_text.vp_plan_session")
        self.values = observations(states, self.config, now, session.state if session is not None else None)
        prices = states.get("prices")
        revision = (ids.get("prices"), prices.last_updated if prices else None, int(now // 900), self.hass.config.time_zone)
        if revision != self.price_revision:
            self.price_revision = revision
            self.band, self.quarters = estimated_bands(prices, now, ZoneInfo(self.hass.config.time_zone),
                                                       self.config.get("low_pct", 30), self.config.get("high_pct", 30))
        self.values["estimated_price_band"] = self.band
        for entity in self.entities:
            if entity.hass is not None:
                entity.async_write_ha_state()

    @callback
    def stop(self):
        if self.unsubscribe:
            self.unsubscribe()
            self.unsubscribe = None


class ObservationEntity(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"quarters"})

    def __init__(self, feed, key):
        self.feed = feed
        self.key = key
        self._attr_unique_id = f"{feed.entry.entry_id}_observation_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, feed.entry.entry_id + "_observations")},
                                            name="VitaPower metingen en advies")
        self._attr_device_class, self._attr_native_unit_of_measurement, self._attr_state_class = FIELDS[key]
        if key == "reason":
            self._attr_options = REASONS
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        elif key == "estimated_price_band":
            self._attr_options = BANDS

    @property
    def native_value(self):
        return self.feed.values.get(self.key)

    @property
    def available(self):
        if self.key == "estimated_price_band":
            return bool(self.feed.quarters)
        return self.native_value is not None

    @property
    def extra_state_attributes(self):
        if self.key == "estimated_price_band" and self.feed.quarters:
            return {"quarters": self.feed.quarters}
        return None


def setup_observations(hass, entry, add):
    feed = ObservationFeed(hass, entry)
    feed.refresh()
    entry.async_on_unload(feed.stop)
    entry.async_on_unload(async_track_time_interval(hass, feed.refresh, timedelta(seconds=5)))
    add(feed.entities)
