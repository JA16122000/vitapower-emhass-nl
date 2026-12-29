"""Exercise read-only Supervisor checks without a Home Assistant host."""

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

        self.store = SimpleNamespace(
            repositories_list=AsyncMock(side_effect=lambda: self.sources),
            addon_info=AsyncMock(return_value=self.app),
            add_repository=AsyncMock(), install_addon=AsyncMock(),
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


    def tearDown(self):
        self.store.add_repository.assert_not_awaited()
        self.store.install_addon.assert_not_awaited()
        self.assertFalse(hasattr(emhass,"async_install_emhass"))

    async def test_status_observes_packages_without_install_or_repository_changes(self):
        self.assertEqual(await emhass.async_emhass_status(self.hass),"repository_missing")
        self.sources.append(self.source)
        self.assertEqual(await emhass.async_emhass_status(self.hass),"available")
        self.app.available=False
        self.assertEqual(await emhass.async_emhass_status(self.hass),"unsupported")
        self.app.installed=True
        self.assertEqual(await emhass.async_emhass_status(self.hass),"installed")
        self.app.repository="wrong"
        self.assertEqual(await emhass.async_emhass_status(self.hass),"unavailable")

    async def test_alternative_app_and_unavailable_status(self):
        self.installed.append(SimpleNamespace(slug="local_emhass-test",name="EMHASS Test"))
        self.assertEqual(await emhass.async_emhass_status(self.hass),"alternative")
        self.client.addons.list.side_effect=ApiError()
        self.assertEqual(await emhass.async_emhass_status(self.hass),"unavailable")

    async def test_container_skips_supervisor(self):
        self.hass.config.components.clear()
        self.assertEqual(await emhass.async_emhass_status(self.hass),"external")
        self.client.addons.list.assert_not_awaited()
