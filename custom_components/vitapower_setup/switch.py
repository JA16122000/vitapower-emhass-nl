"""Explicit opt-in to updates of the complete VitaPower installation."""
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([AutomaticUpdates(entry.runtime_data["release_updater"])])


class AutomaticUpdates(SwitchEntity):
    _attr_name = "VitaPower automatisch bijwerken"
    _attr_icon = "mdi:cloud-sync"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, manager):
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_automatic_updates"

    @property
    def is_on(self):
        return self.manager.enabled

    async def async_added_to_hass(self):
        self.manager.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self.manager.listeners.discard(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs):
        await self.manager.set_enabled(True)

    async def async_turn_off(self, **kwargs):
        await self.manager.set_enabled(False)
