"""Offer the stable EMHASS app through the local Home Assistant Supervisor."""

import asyncio


REPOSITORY = "https://github.com/davidusb-geek/emhass-add-on"
APP_SLUG = "5b918bf2_emhass"
_INSTALL_LOCK = "vitapower_setup_emhass_install_lock"


async def _inspect(client):
    """Return status and the slug of the stable app from its official repository."""
    installed = await client.addons.list()
    if any(app.slug == APP_SLUG for app in installed):
        return "installed", APP_SLUG
    if any(app.name.casefold().startswith("emhass") or app.slug.endswith("_emhass") for app in installed):
        return "alternative", None

    repositories = await client.store.repositories_list()
    source = next((repo for repo in repositories
                   if repo.source.rstrip("/").removesuffix(".git").casefold() == REPOSITORY), None)
    if source is None:
        return "repository_missing", None

    slug = source.slug + "_emhass"
    # The repository also ships emhass-test. Only the stable sibling is eligible.
    app = await client.store.addon_info(slug)
    if app.slug != slug or app.repository != source.slug:
        return "unavailable", None
    if app.installed:
        return "installed", slug
    return ("available" if app.available else "unsupported"), slug


async def async_emhass_status(hass):
    """Read installed apps and the store without changing either."""
    if "hassio" not in hass.config.components:
        return "external"
    # The Supervisor dependency is only installed on supervised systems.
    from aiohasupervisor import SupervisorError
    from homeassistant.components.hassio import get_supervisor_client

    try:
        status, _ = await _inspect(get_supervisor_client(hass))
    except (SupervisorError, KeyError):
        # Core's Supervisor integration can be loaded before its client is ready.
        return "unavailable"
    return status


async def async_install_emhass(hass, *, confirmed):
    """Install only after consent. Leave existing apps and their configuration alone."""
    if confirmed is not True or "hassio" not in hass.config.components:
        return await async_emhass_status(hass)

    from aiohasupervisor import AddonNotSupportedError, StoreRepositoryAlreadyAddedError, SupervisorError
    from aiohasupervisor.models import StoreAddRepository
    from homeassistant.components.hassio import get_supervisor_client

    async with hass.data.setdefault(_INSTALL_LOCK, asyncio.Lock()):
        try:
            client = get_supervisor_client(hass)
            status, slug = await _inspect(client)
            if status == "repository_missing":
                try:
                    await client.store.add_repository(StoreAddRepository(repository=REPOSITORY))
                except StoreRepositoryAlreadyAddedError:
                    # The user or another Supervisor client added it after the snapshot.
                    pass
                status, slug = await _inspect(client)
                if status == "repository_missing":
                    return "unavailable"
            if status != "available":
                return status
            await client.store.install_addon(slug)
        except AddonNotSupportedError:
            return "unsupported"
        except (SupervisorError, KeyError):
            # A lost response or a concurrent external install can follow a successful write.
            status = await async_emhass_status(hass)
            return status if status in ("installed", "alternative", "unsupported") else "unavailable"
        status = await async_emhass_status(hass)
        return status if status in ("installed", "alternative") else "unavailable"
