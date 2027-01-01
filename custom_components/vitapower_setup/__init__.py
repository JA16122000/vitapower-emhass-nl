"""Single VitaPower entry. Installation, updates and restarts belong to the user."""
import asyncio
from pathlib import Path
from uuid import uuid4

from homeassistant.const import Platform, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from .const import GUARDS, LIMITS


@callback
def async_invalidate_profile(hass, entry):
    """Revoke manual confirmation before changing settings. Never write HA states."""
    if entry is None:
        return None
    revision = uuid4().hex
    hass.config_entries.async_update_entry(entry, data={**entry.data, "profile_revision": revision,
                                                          "profile_change_pending": True})
    config = getattr(entry, "runtime_data", None)
    if isinstance(config, dict):
        config["confirmed_profile"] = None
        if status := config.get("status_entity"):
            status.async_write_ha_state()
    return revision


async def async_setup_entry(hass, entry):
    from . import driver
    from .frontend import async_setup_frontend
    from .setup_files import read_settings

    read_revision = entry.data.get("profile_revision")
    try:
        config = await hass.async_add_executor_job(read_settings, Path(hass.config.path()), entry.data)
    except (OSError, ValueError):
        config = {}
    if entry.data.get("release_update_pending") or not entry.data.get("driver"):
        config["confirmed_profile"] = None
    config["read_profile_revision"] = read_revision
    entry.runtime_data = config
    await async_setup_frontend(hass, entry)
    await driver.async_prepare(hass, entry)
    platforms = [Platform.SENSOR, *driver.extra_platforms(entry)]
    config["platforms"] = platforms
    try:
        if (entry.data.get("driver", {}).get("read_only") is False
                and not entry.data.get("release_update_pending")
                and not entry.data.get("profile_change_pending")
                and not config.get("profile_change_pending")):
            await _async_sync_settings(hass, entry)
        await hass.config_entries.async_forward_entry_setups(entry, platforms)
        await driver.async_start(entry)
        runtime = config.get("driver")
        if runtime is not None and runtime.controller is not None:
            from .driver.restart import register_prepare
            register_prepare(hass, entry)
            from .driver.zero_restart import register
            register(hass, entry)
            if config.get("restart_verified") is True:
                from .startup import async_watch_clean_start
                async_watch_clean_start(hass, entry)
    except BaseException:
        try:
            await driver.async_stop(entry)
        finally:
            driver.close(entry)
        raise
    return True


async def async_unload_entry(hass, entry):
    from . import driver

    await driver.async_stop(entry)
    unloaded = await hass.config_entries.async_unload_platforms(entry, entry.runtime_data["platforms"])
    if unloaded:
        driver.close(entry)
    return unloaded


async def _async_sync_settings(hass, entry):
    lock = asyncio.Lock()

    async def sync():
        """Apply only explicitly chosen package helpers; never arm or dispatch the battery."""
        if lock.locked():
            return
        async with lock:
            pending = dict(entry.data.get("pending_helpers", {}))
            for entity, wanted in list(pending.items()):
                if any(not hass.states.is_state(guard, "off") for guard in GUARDS):
                    break
                state = hass.states.get(entity)
                if state is None or state.state in ("unknown", "unavailable"):
                    continue
                if entity == "input_select.vp_price_source":
                    if wanted not in state.attributes.get("options", []):
                        continue
                    domain, service, field = "input_select", "select_option", "option"
                    matches = state.state == wanted
                elif entity.removeprefix("input_number.vp_") in LIMITS and entity.startswith("input_number.vp_"):
                    domain, service, field = "input_number", "set_value", "value"
                    try:
                        matches = float(state.state) == float(wanted)
                    except (ValueError, TypeError):
                        continue
                else:
                    continue
                if not matches:
                    try:
                        await hass.services.async_call(domain, service, {"entity_id": entity, field: wanted}, blocking=True)
                    except HomeAssistantError:
                        continue
                del pending[entity]
            if pending != entry.data.get("pending_helpers", {}):
                hass.config_entries.async_update_entry(entry, data={**entry.data, "pending_helpers": pending})

    @callback
    def changed(_):
        if entry.data.get("pending_helpers"):
            entry.async_create_background_task(hass, sync(), "VitaPower-installatie afronden")

    if entry.data.get("pending_helpers") and not entry.data.get("read_only"):
        ids = [*GUARDS, *entry.data["pending_helpers"]]
        entry.async_on_unload(async_track_state_change_event(hass, ids, changed))
        entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STARTED, changed))
        await sync()
