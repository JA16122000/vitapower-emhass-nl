"""Report and install the complete release rather than just its setup component."""
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from .release_update import REPOSITORY, active_graph_revision


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([CompleteRelease(entry.runtime_data["release_updater"])])


class CompleteRelease(UpdateEntity):
    _attr_name = "VitaPower volledige installatie"
    _attr_title = "VitaPower met EMHASS NL"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS | UpdateEntityFeature.RELEASE_NOTES
    )

    async def async_release_notes(self) -> str | None:
        """Show the selected GitHub release in the full installation update dialog."""
        release = self.manager.latest
        if not release or release.get("tag_name") != self.latest_version:
            return None
        body = release.get("body")
        return (body.strip() or None) if isinstance(body, str) else None

    def __init__(self, manager):
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_complete_release"

    @property
    def installed_version(self):
        return self.manager.entry.data.get("release_update_applied") or "Niet gecontroleerd"

    @property
    def latest_version(self):
        latest = self.manager.latest
        return latest["tag_name"] if latest else self.manager.entry.data.get("release_update_applied")

    @property
    def release_url(self):
        return f"https://github.com/{REPOSITORY}/releases/tag/{self.latest_version}" if self.latest_version else None

    @property
    def in_progress(self):
        return self.manager.busy or bool(self.manager.pending)

    @property
    def auto_update(self):
        return self.manager.enabled

    @property
    def extra_state_attributes(self):
        from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL

        txn = self.manager.pending or {}
        modules = self.manager.hass.data.get(DATA_EXTRA_MODULE_URL)
        revision = active_graph_revision(self.manager.entry.runtime_data.get("frontend_revision"),
                                         getattr(modules,"urls",()))
        return {"running_component": self.manager.running_version, "update_stage": txn.get("stage"),
                "vitapower_graph_revision": revision,
                "target_version": txn.get("version"), "last_error": self.manager.error,
                "check_interval_minutes": 5, "include_prereleases": self.manager.entry.data.get("auto_update_prereleases", False),
                "waiting_to_resume": self.manager.entry.data.get("release_update_resume", False)}

    async def async_added_to_hass(self):
        self.manager.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self.manager.listeners.discard(self.async_write_ha_state))

    async def async_update(self):
        await self.manager.check()

    async def async_install(self, version, backup, **kwargs):
        await self.manager.check(install=True)
        if self.manager.error:
            raise HomeAssistantError(self.manager.error)
