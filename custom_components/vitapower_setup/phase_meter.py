"""Verify the physical meter identity independently of translated or renamed entity IDs."""
from homeassistant.helpers import device_registry as dr, entity_registry as er


def phase_sources(hass, profile, meters):
    phase = profile.partition("@")[2].partition("-")[0].lower()
    if phase not in ("l1", "l2", "l3"):
        return None
    registry = er.async_get(hass)
    sources = {}
    owners = set()
    for key, channel, unit in (("grid", "power", "w"), ("current", "current", "a"), ("voltage", "voltage", "v")):
        mapping = meters.get(key, {})
        entity = mapping.get("entity")
        item = registry.async_get(entity) if entity else None
        if (not item or item.disabled_by or item.platform != "homewizard" or not item.config_entry_id
                or not item.device_id or mapping.get("polarity") != 1
                or not item.unique_id.endswith(f"_active_{channel}_{phase}_{unit}")):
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
