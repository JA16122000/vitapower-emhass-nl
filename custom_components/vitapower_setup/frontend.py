"""Serve only the public dashboard assets shipped with this integration."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import callback

from .const import DOMAIN

ASSETS = Path(__file__).parent / "www"
BASE_URL = f"/{DOMAIN}/static"
CARD = "vitapower-plan-card.js"
RESOURCE_KEY = f"{DOMAIN}_frontend"


def _read_revision():
    """Read immutable package metadata off the event loop."""
    manifest = json.loads((ASSETS.parent / "manifest.json").read_bytes())
    return manifest["version"], sha256((ASSETS / CARD).read_bytes()).hexdigest()[:16]


async def async_setup_frontend(hass, entry):
    """Register the HTTP path once per Core. Release our module on unload."""
    resource = hass.data.setdefault(RESOURCE_KEY, {"lock": asyncio.Lock(), "entries": set()})
    async with resource["lock"]:
        if "revision" not in resource:
            version, revision = await hass.async_add_executor_job(_read_revision)
            await hass.http.async_register_static_paths(
                [StaticPathConfig(BASE_URL, str(ASSETS), False)]
            )
            resource.update(version=version, revision=revision, url=f"{BASE_URL}/{CARD}?vp_rev={revision}")
        entry.runtime_data.update(package_version=resource["version"], frontend_revision=resource["revision"])
        entries = resource["entries"]
        if entry.entry_id in entries:
            return
        if not entries:
            add_extra_js_url(hass, resource["url"])
        entries.add(entry.entry_id)

        @callback
        def remove_module():
            if entry.entry_id in entries:
                entries.remove(entry.entry_id)
                if not entries:
                    remove_extra_js_url(hass, resource["url"])

        entry.async_on_unload(remove_module)
