"""Local installation diagnostics and guarded completion of user-selected helper values."""
import asyncio
from pathlib import Path
from uuid import uuid4

from homeassistant.const import Platform, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers import entity_registry as er
from .const import DOMAIN, DRIVER, GUARDS, LIMITS
from .setup_files import read_settings
from .release_files import read_only_driver

PLATFORMS = [Platform.SENSOR, Platform.SWITCH, Platform.UPDATE]


@callback
def async_invalidate_profile(hass, entry):
    """Revoke the old confirmation before handing the settings transaction to an executor."""
    if entry is None:
        return None
    revision = uuid4().hex
    hass.config_entries.async_update_entry(entry, data={**entry.data, "profile_revision": revision,
                                                         "profile_change_pending": True})
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_installation_status")
    state = hass.states.get(entity_id) if entity_id else None
    if state is not None and state.attributes.get("confirmed_profile") is not None:
        hass.states.async_set(entity_id, "wachten", {**state.attributes, "confirmed_profile": None,
                                                     "summary": "De installatiehulp verwerkt de profielwijziging."})
    return revision


async def _async_pair_reader(hass, entry):
    """Consume a single user-approved import at startup, with no retry loop."""
    host = entry.data.get("read_only_pending")
    if (not host or entry.data.get("read_only") is not True
            or entry.data.get("installation_mode") != "monitor"):
        return
    reason = "cannot_connect"
    try:
        current = await hass.async_add_executor_job(read_only_driver, Path(hass.config.path()))
        if entry.data.get("read_only_pending") != host:
            return
        if current == "afwezig":
            reason = "driver_missing"
        elif hass.config_entries.async_entries(DRIVER):
            reason = "already_configured"
        else:
            result = await hass.config_entries.flow.async_init(
                DRIVER, context={"source": "import"},
                data={"host": host, "port": 502, "unit_id": 85, "read_only": True})
            if result["type"] == "create_entry":
                reason = None
            elif result.get("reason") == "not_a_vitapower":
                reason = "not_a_vitapower"
    except (HomeAssistantError, OSError, ValueError, ImportError, TimeoutError):
        # No external exception text or IP address in the status entity.
        reason = "cannot_connect"
    finally:
        if entry.data.get("read_only_pending") == host:
            data = dict(entry.data)
            data.pop("read_only_pending", None)
            hass.config_entries.async_update_entry(entry, data={**data, "read_only_error": reason})


async def async_setup_entry(hass, entry):
    from .release_update import ReleaseUpdater, disk_version, installed_graph_revision

    read_revision = entry.data.get("profile_revision")
    try:
        config = await hass.async_add_executor_job(read_settings, Path(hass.config.path()))
    except (OSError, ValueError):
        config = {}
    config["read_profile_revision"] = read_revision
    version = await hass.async_add_executor_job(disk_version)
    config["frontend_revision"] = await hass.async_add_executor_job(installed_graph_revision, Path(hass.config.path()))
    updater = config["release_updater"] = ReleaseUpdater(hass, entry, version)
    entry.runtime_data = config
    if (not entry.data.get("read_only") and entry.data.get("installation_mode") != "monitor"
            and (config.get("confirmed_profile") or entry.data.get("installation_mode") == "guided")):
        from .bediening import setup_panel
        setup_panel(hass, entry)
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
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Do not load freshly placed Python in a running Core. A new process sees
    # the driver at normal integration discovery time, before this event fires.
    if entry.data.get("read_only_pending") and not hass.is_running:
        @callback
        def pair_reader(_):
            entry.async_create_background_task(hass, _async_pair_reader(hass, entry), "VitaPower uitlezen")

        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, pair_reader))
    updater.start()
    return True


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
