"""Resolve only this entry's registered control panel, also after renaming."""
from .const import DOMAIN


def panel_state(hass, entry):
    """Never take authorization from a lookalike entity or restored state."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    uid = f"{entry.entry_id}_bediening"
    eid = registry.async_get_entity_id("sensor", DOMAIN, uid)
    row = registry.async_get(eid) if eid else None
    if (not row or row.disabled_by or row.platform != DOMAIN or row.unique_id != uid
            or row.config_entry_id != entry.entry_id):
        return None
    item = hass.states.get(eid)
    if (not item or item.state in ("unknown", "unavailable") or item.attributes.get("restored")
            or item.attributes.get("vitapower_panel") is not True):
        return None
    return item
