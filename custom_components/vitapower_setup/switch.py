"""Separate controls for stable updates and beta announcements."""
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory


async def async_setup_entry(hass, entry, async_add_entities):
    manager = entry.runtime_data["release_updater"]
    async_add_entities([AutomaticUpdates(manager), BetaVisibility(manager)])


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


class BetaVisibility(AutomaticUpdates):
    """A display preference, never permission to install."""
    _attr_name = "VitaPower bètaversies weergeven"
    _attr_icon = "mdi:flask-outline"

    def __init__(self, manager):
        super().__init__(manager)
        self._attr_unique_id = f"{manager.entry.entry_id}_show_beta_releases"

    @property
    def is_on(self):
        return self.manager.show_betas

    async def async_turn_on(self, **kwargs):
        self.manager.set_show_betas(True)

    async def async_turn_off(self, **kwargs):
        self.manager.set_show_betas(False)
