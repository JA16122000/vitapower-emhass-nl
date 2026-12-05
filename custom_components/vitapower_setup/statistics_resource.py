"""Install Statistics Graph Chart Card through Home Assistant Marketplace."""
import asyncio
import logging


REPOSITORY = "cataseven/Statistics-Graph-Chart-Card"
REPOSITORY_ID = "1034932856"
_LOGGER = logging.getLogger(__name__)


async def async_prepare_statistics(hass):
    """Called by the confirmed full installer. Preserve any version the owner already uses."""
    if "marketplace" not in hass.config.components:
        return False
    from homeassistant.components.marketplace.const import SIGNAL_REPOSITORY_INSTALLED
    from homeassistant.components.marketplace.exceptions import MarketplaceError
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    entries = hass.config_entries.async_entries("marketplace")
    manager = next((entry.runtime_data for entry in entries
                    if getattr(entry, "runtime_data", None) is not None), None)
    if manager is None:
        return False
    lock = hass.data.setdefault("vitapower_setup_statistics_lock", asyncio.Lock())
    async with lock:
        repo = manager.repositories.get_by_id(REPOSITORY_ID)
        if repo is None or repo.data.full_name.casefold() != REPOSITORY.casefold():
            return False
        if repo.data.installed:
            return True
        # Use the same first-run acceptance check as the Marketplace update service for automation.
        if not manager.warning_acceptances or not repo.can_install:
            return False
        try:
            await repo.async_install_repository()
        except (MarketplaceError, OSError, TimeoutError) as exc:
            _LOGGER.warning("Statistics Graph-installatie via Marktplaats: %s", type(exc).__name__)
        finally:
            if repo.data.installed:
                async_dispatcher_send(hass, SIGNAL_REPOSITORY_INSTALLED, repo)
        return bool(repo.data.installed)
