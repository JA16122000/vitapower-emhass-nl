"""Report availability of the optional EMHASS app without managing the store."""

REPOSITORY = "https://github.com/davidusb-geek/emhass-add-on"
APP_SLUG = "5b918bf2_emhass"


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
