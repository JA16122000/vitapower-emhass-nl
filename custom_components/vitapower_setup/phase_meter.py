"""Verify the physical meter identity independently of translated or renamed entity IDs."""
import math
from datetime import UTC, datetime

from homeassistant.helpers import device_registry as dr, entity_registry as er

CHANNELS = {"grid": ("power", "W"), "current": ("current", "A"), "voltage": ("voltage", "V")}


def phase_sources(hass, profile, meters):
    phase = profile.partition("@")[2].partition("-")[0].lower()
    return _sources(hass, phase, meters)


def _sources(hass, phase, meters):
    if phase not in ("l1", "l2", "l3"):
        return None
    registry = er.async_get(hass)
    sources = {}
    owners = set()
    for key, (channel, unit) in CHANNELS.items():
        mapping = meters.get(key, {})
        entity = mapping.get("entity")
        item = registry.async_get(entity) if entity else None
        if (not item or item.disabled_by or item.platform != "homewizard" or not item.config_entry_id
                or not item.device_id or mapping.get("polarity") != 1
                or not item.unique_id.endswith(f"_active_{channel}_{phase}_{unit.lower()}")):
            return None
        owners.add((item.config_entry_id, item.device_id))
        sources[key] = entity
    if len(owners) != 1:
        return None
    entry_id, device_id = owners.pop()
    device = dr.async_get(hass).async_get(device_id)
    if not device or device.model_id != "HWE-P1" or entry_id not in device.config_entries:
        return None
    return sources


def phase_choices(hass, phase):
    """Suggest complete live native P1 channel sets; never join separate meters."""
    if phase not in ("l1", "l2", "l3"):
        return []
    registry = er.async_get(hass)
    groups = {}
    now = datetime.now(UTC).timestamp()
    for item in registry.entities.values():
        if (item.domain != "sensor" or item.platform != "homewizard" or item.disabled_by
                or not item.config_entry_id or not item.device_id):
            continue
        for key, (channel, unit) in CHANNELS.items():
            if not item.unique_id.endswith(f"_active_{channel}_{phase}_{unit.lower()}"):
                continue
            state = hass.states.get(item.entity_id)
            if not state or state.attributes.get("restored") or state.attributes.get("unit_of_measurement") != unit:
                continue
            try:
                if not math.isfinite(float(state.state)) or not 0 <= now-state.last_reported.timestamp() <= 20:
                    continue
            except (AttributeError, TypeError, ValueError):
                continue
            owner = (item.config_entry_id, item.device_id)
            groups.setdefault(owner, {}).setdefault(key, []).append(item.entity_id)
    result = []
    for channels in groups.values():
        if set(channels) != set(CHANNELS) or any(len(ids) != 1 for ids in channels.values()):
            continue
        meters = {key: {"entity": ids[0], "polarity": 1} for key, ids in channels.items()}
        sources = _sources(hass, phase, meters)
        if sources:
            result.append(sources)
    return result
