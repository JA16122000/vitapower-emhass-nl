"""Local installation diagnostics and guarded completion of user-selected helper values."""
import asyncio
from pathlib import Path

from homeassistant.const import Platform, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from .const import GUARDS, LIMITS
from .setup_files import read_settings


async def async_setup_entry(hass, entry):
    try:
        config = await hass.async_add_executor_job(read_settings, Path(hass.config.path()))
    except (OSError, ValueError):
        config = {}
    entry.runtime_data = config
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

    if entry.data.get("pending_helpers"):
        ids = [*GUARDS, *entry.data["pending_helpers"]]
        entry.async_on_unload(async_track_state_change_event(hass, ids, changed))
        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, changed))
        await sync()
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.SENSOR])
    return True


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, [Platform.SENSOR])
