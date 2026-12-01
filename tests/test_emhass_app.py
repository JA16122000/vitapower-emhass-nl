"""Exercise optional Supervisor provisioning without a Home Assistant host."""

import asyncio
from collections import namedtuple
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


MODULE = Path(__file__).resolve().parents[1] / "custom_components/vitapower_setup/emhass_app.py"
spec = importlib.util.spec_from_file_location("vitapower_emhass_app", MODULE)
emhass = importlib.util.module_from_spec(spec)
spec.loader.exec_module(emhass)


class ApiError(Exception):
    pass


class Unsupported(ApiError):
    pass


class RepositoryExists(ApiError):
    pass


RepositoryRequest = namedtuple("RepositoryRequest", ["repository"])


class ProvisionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = SimpleNamespace(config=SimpleNamespace(components={"hassio"}), data={})
        self.installed = []
        self.sources = []
        self.source = SimpleNamespace(slug="5b918bf2", source=emhass.REPOSITORY)
        self.app = SimpleNamespace(slug=emhass.APP_SLUG, repository=self.source.slug,
                                   installed=False, available=True, name="EMHASS")

        async def add_repository(options):
            self.assertEqual(options.repository, emhass.REPOSITORY)
            self.sources.append(self.source)

        async def install(slug):
            self.assertEqual(slug, emhass.APP_SLUG)
            await asyncio.sleep(0)
            self.installed.append(self.app)

        self.store = SimpleNamespace(
            repositories_list=AsyncMock(side_effect=lambda: self.sources),
            addon_info=AsyncMock(return_value=self.app),
            add_repository=AsyncMock(side_effect=add_repository),
            install_addon=AsyncMock(side_effect=install),
        )
        self.client = SimpleNamespace(store=self.store,
                                      addons=SimpleNamespace(list=AsyncMock(side_effect=lambda: self.installed)))
        modules = {
            "aiohasupervisor": SimpleNamespace(SupervisorError=ApiError, AddonNotSupportedError=Unsupported,
                                               StoreRepositoryAlreadyAddedError=RepositoryExists),
            "aiohasupervisor.models": SimpleNamespace(StoreAddRepository=RepositoryRequest),
            "homeassistant.components.hassio": SimpleNamespace(get_supervisor_client=Mock(return_value=self.client)),
        }
        self.enterContext(patch.dict(sys.modules, modules))

    async def test_read_and_decline_leave_missing_repository_alone(self):
        self.assertEqual(await emhass.async_emhass_status(self.hass), "repository_missing")
        for consent in (False, None, "yes", 1):
            self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=consent), "repository_missing")
        self.store.add_repository.assert_not_awaited()
        self.store.install_addon.assert_not_awaited()

    async def test_container_never_needs_the_supervisor_client(self):
        self.hass.config.components.clear()
        self.assertEqual(await emhass.async_emhass_status(self.hass), "external")
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "external")
        self.client.addons.list.assert_not_awaited()

    async def test_two_confirmations_do_not_double_install(self):
        results = await asyncio.gather(*(emhass.async_install_emhass(self.hass, confirmed=True) for _ in range(2)))
        self.assertEqual(results, ["installed", "installed"])
        self.store.add_repository.assert_awaited_once_with(RepositoryRequest(emhass.REPOSITORY))
        self.store.install_addon.assert_awaited_once_with(emhass.APP_SLUG)
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "installed")
        self.store.install_addon.assert_awaited_once()

    async def test_existing_app_and_alternative_are_left_as_they_are(self):
        for app, state in ((self.app, "installed"),
                           (SimpleNamespace(slug="local_emhass-test", name="EMHASS Test"), "alternative")):
            with self.subTest(state=state):
                self.installed[:] = [app]
                self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), state)
                self.store.add_repository.assert_not_awaited()
                self.store.install_addon.assert_not_awaited()

    async def test_existing_repository_missing_app_or_architecture(self):
        self.sources.append(self.source)
        self.assertEqual(await emhass.async_emhass_status(self.hass), "available")
        self.app.available = False
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "unsupported")
        self.app.available = True
        self.app.repository = "other"
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "unavailable")
        self.store.addon_info.side_effect = ApiError
        self.assertEqual(await emhass.async_emhass_status(self.hass), "unavailable")
        self.store.add_repository.assert_not_awaited()
        self.store.install_addon.assert_not_awaited()

    async def test_raced_repository_and_lost_install_response(self):
        async def other_client_adds(options):
            self.sources.append(self.source)
            raise RepositoryExists

        async def lost_response(slug):
            self.installed.append(self.app)
            raise ApiError

        self.store.add_repository.side_effect = other_client_adds
        self.store.install_addon.side_effect = lost_response
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "installed")
        self.store.install_addon.assert_awaited_once_with(emhass.APP_SLUG)

    async def test_retry_after_failed_install_preserves_confirmed_repository(self):
        install = self.store.install_addon.side_effect
        self.store.install_addon.side_effect = ApiError
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "unavailable")
        self.store.install_addon.side_effect = install
        self.assertEqual(await emhass.async_install_emhass(self.hass, confirmed=True), "installed")
        self.store.add_repository.assert_awaited_once()
        self.assertEqual(self.store.install_addon.await_count, 2)
