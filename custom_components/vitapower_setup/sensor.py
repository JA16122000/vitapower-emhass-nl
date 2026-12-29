"""Diagnostic status of the installed VitaPower planning and control packages."""
from datetime import timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.const import EntityCategory
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .diagnose import check_installation, daily_energy_entities
from .setup_files import INSTALLATION_PROFILES

SCAN_INTERVAL = timedelta(seconds=15)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    from .observation_entities import setup_observations

    async_add_entities([SetupStatus(entry)], True)
    setup_observations(hass, entry, async_add_entities)

    # No entities or subscriptions for unsupported meter combinations.
    from .cycle_entity import setup_cycle
    setup_cycle(hass, entry, async_add_entities)

    config = entry.runtime_data
    mode = entry.data.get("installation_mode")
    if (not entry.data.get("read_only") and mode != "monitor"
            and (config.get("confirmed_profile") or mode == "guided")):
        async_add_entities([PanelSensor(entry)])

    from .driver import async_setup_sensors
    await async_setup_sensors(hass, entry, async_add_entities)


class PanelSensor(SensorEntity):
    """Registered heartbeat and manual control status for a single installation."""

    _attr_name = "VP bediening"
    _attr_icon = "mdi:battery-sync"
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry):
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_bediening"
        self._attr_native_value = None
        self._ready = False

    async def async_added_to_hass(self):
        from .bediening import Panel
        await super().async_added_to_hass()
        self._ready = False
        self._panel = Panel(self.hass, self._entry, self._report)
        self._panel.attach(self.async_on_remove)
        self._ready = True

    @callback
    def _report(self, value, attributes):
        runtime = self._entry.runtime_data
        self._attr_native_value = value
        self._attr_extra_state_attributes = {
            **attributes, "vitapower_panel": True,
            "package_version": runtime.get("package_version"),
            "vitapower_graph_revision": runtime.get("frontend_revision"),
        }
        # Home Assistant writes the initial state after async_added_to_hass.
        if self._ready:
            self.async_write_ha_state()


class SetupStatus(SensorEntity):
    _attr_name = "VP installatiestatus"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:clipboard-check-outline"

    def __init__(self, entry: ConfigEntry):
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_installation_status"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        runtime = self._entry.runtime_data
        runtime["status_entity"] = self

        @callback
        def detach():
            if runtime.get("status_entity") is self:
                runtime.pop("status_entity")

        self.async_on_remove(detach)

    def _profile_held(self):
        config = getattr(self._entry, "runtime_data", None) or {}
        return (self._entry.data.get("profile_change_pending")
                or config.get("read_profile_revision") != self._entry.data.get("profile_revision"))

    @property
    def extra_state_attributes(self):
        attrs = self._attr_extra_state_attributes or {}
        config = getattr(self._entry, "runtime_data", None) or {}
        # Even a state write scheduled before a save must not republish its old profile.
        if self._profile_held() or attrs.get("confirmed_profile") != config.get("confirmed_profile"):
            return {**attrs, "confirmed_profile": None}
        return attrs

    async def async_update(self) -> None:
        config = getattr(self._entry, "runtime_data", None)
        if self._profile_held():
            config = {**(config or {}), "profile_change_pending": True}
        counters = daily_energy_entities(er.async_get(self.hass), config)
        phase_channels = None
        profile = (config or {}).get("confirmed_profile")
        if profile and "@L" in profile:
            from .phase_meter import phase_sources

            phase_channels = phase_sources(self.hass, profile, config.get("meters", {}))
            if not phase_channels:
                config = {**config, "confirmed_profile": None, "phase_channels_missing": True}
        report = check_installation(self.hass, config=config, daily_energy=counters,
                                    installation_mode=self._entry.data.get("installation_mode"),
                                    supported_profiles=INSTALLATION_PROFILES,
                                    reader=self._entry.data if self._entry.data.get("read_only") else None)
        if phase_channels and report.get("confirmed_profile") == profile:
            report["phase_sources"] = phase_channels
        self._attr_native_value = report.pop("status")
        self._attr_extra_state_attributes = report
