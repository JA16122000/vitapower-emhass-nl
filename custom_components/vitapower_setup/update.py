"""Report and install the complete release rather than just its setup component."""
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from .release_update import REPOSITORY, active_graph_revision, version_key


async def async_setup_entry(hass, entry, async_add_entities):
    manager = entry.runtime_data["release_updater"]
    async_add_entities([CompleteRelease(manager), BetaRelease(manager)])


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
        applied = self.manager.entry.data.get("release_update_applied")
        if latest and version_key(latest["tag_name"]) >= version_key(self.manager.running_version):
            return latest["tag_name"]
        return applied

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
                "check_interval_minutes": 5, "include_prereleases": False,
                "show_beta_releases": self.manager.show_betas,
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


class BetaRelease(UpdateEntity):
    """Advisory only. Generic HA update actions cannot approve a test build."""
    _attr_name = "VitaPower bètaversie"
    _attr_title = "VitaPower · Bètaversie"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_supported_features = UpdateEntityFeature.RELEASE_NOTES
    _attr_auto_update = False

    def __init__(self, manager):
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_beta_release"

    @property
    def installed_version(self):
        return self.manager.entry.data.get("release_update_applied") or self.manager.running_version

    @property
    def latest_version(self):
        offer = self.manager.beta_offer
        return offer["tag_name"] if offer else self.installed_version

    @property
    def release_url(self):
        if self.manager.beta_offer:
            return f"https://github.com/{REPOSITORY}/releases/tag/{self.latest_version}"
        return None

    @property
    def release_summary(self):
        if self.manager.beta_offer:
            return ("Testversie. Lees de wijzigingen en bevestig deze versie afzonderlijk via "
                    "VitaPower installatiehulp → Opnieuw configureren.")
        return None

    async def async_release_notes(self):
        offer = self.manager.beta_offer
        if not offer:
            return None
        notes = offer.get("body")
        return self.release_summary + ("\n\n" + notes.strip() if isinstance(notes, str) else "")

    async def async_added_to_hass(self):
        self.manager.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self.manager.listeners.discard(self.async_write_ha_state))
