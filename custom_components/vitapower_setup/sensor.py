"""Diagnostic status of the installed VitaPower planning and control packages."""
from datetime import timedelta

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.const import EntityCategory
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .diagnose import check_installation, daily_energy_entities

SCAN_INTERVAL = timedelta(seconds=15)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([SetupStatus(entry)], True)


class SetupStatus(SensorEntity):
    _attr_name = "VP installatiestatus"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:clipboard-check-outline"

    def __init__(self, entry: ConfigEntry):
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_installation_status"

    async def async_update(self) -> None:
        config = getattr(self._entry, "runtime_data", None)
        counters = daily_energy_entities(er.async_get(self.hass), config)
        report = check_installation(self.hass, config=config, daily_energy=counters)
        self._attr_native_value = report.pop("status")
        self._attr_extra_state_attributes = report
