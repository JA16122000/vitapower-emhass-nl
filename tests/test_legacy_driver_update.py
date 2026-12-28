"""Verify the legacy update against an isolated registry and the real bundled driver catalogue."""
import asyncio
from dataclasses import dataclass, replace
from enum import Enum
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_release_update import ROOT, bundle, module, updater


DRIVER = "alphaess_modbus_vitapower"
NL = ROOT / "driver_nl" / DRIVER
VERSION = json.loads((NL / "manifest.json").read_text(encoding="utf-8"))["version"]
OLD_ID = "1456417087"
OLD_REPO = "https://github.com/onsmam/HA-Alphaess-vitapower"
ENTITY = "update.hernoemde_oude_driver"
OWN = "update.vitapower_volledige_installatie"


@dataclass(frozen=True)
class Row:
    entity_id: str = ENTITY
    platform: str = "marketplace"
    unique_id: str = OLD_ID
    device_id: str = "old-device"
    disabled_by: str | None = None
    id: str = "onsmam-registry-id"


class Registry:
    def __init__(self):
        self.rows = {ENTITY: Row(), OWN: Row(OWN, unique_id="1479289632", device_id="own-device", id="own-id")}
        self.writes = []

    def async_get_entity_id(self, domain, platform, unique_id):
        return next((key for key, row in self.rows.items() if key.startswith(domain + ".")
                     and (row.platform, row.unique_id) == (platform, unique_id)), None)

    def async_get(self, entity_id):
        return self.rows.get(entity_id)

    def async_update_entity(self, entity_id, *, disabled_by):
        self.writes.append((entity_id, disabled_by))
        self.rows[entity_id] = replace(self.rows[entity_id], disabled_by=disabled_by)
        return self.rows[entity_id]


class VitaPowerRuntimeData:
    pass


class EntryState(Enum):
    LOADED = "loaded"
    SETUP_RETRY = "setup_retry"


class LegacyUpdate(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (self.root / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
        self.active = self.root / "custom_components" / DRIVER
        shutil.copytree(NL, self.active, ignore=shutil.ignore_patterns("__pycache__"))
        self.attrs = {"auto_update": False, "in_progress": False, "update_percentage": None,
                      "installed_version": "0.4.0", "latest_version": "0.6.0",
                      "release_url": OLD_REPO + "/releases/tag/0.6.0"}
        self.states = {ENTITY: SimpleNamespace(state="on", attributes=self.attrs)}
        self.entry = SimpleNamespace(runtime_data=VitaPowerRuntimeData(), state=EntryState.LOADED, disabled_by=None)
        self.entries = [self.entry]
        self.hass = SimpleNamespace(data={},
            config=SimpleNamespace(path=lambda: str(self.root)), is_running=True,
            config_entries=SimpleNamespace(
                async_entries=lambda domain: self.entries if domain == DRIVER else [],
                async_update_entry=lambda entry, data: setattr(entry, "data", data)),
            states=self.states, async_add_executor_job=asyncio.to_thread,
        )
        self.registry = Registry()
        er = SimpleNamespace(async_get=lambda hass: self.registry,
                             RegistryEntryDisabler=SimpleNamespace(USER="user", INTEGRATION="integration"))
        self.enterContext(patch.object(updater, "er", er))
        self.device = SimpleNamespace(identifiers={("marketplace", OLD_ID)},
                                      configuration_url=f"homeassistant://marketplace/repository/{OLD_ID}")
        devices = SimpleNamespace(async_get=lambda hass: SimpleNamespace(
            async_get=lambda device_id: self.device if device_id == "old-device" else None))
        self.const = module("const", DRIVER_VERSION=VERSION)
        self.enterContext(patch.dict(sys.modules, {
            "homeassistant.helpers": module("homeassistant.helpers", device_registry=devices),
            f"custom_components.{DRIVER}.const": self.const,
            f"custom_components.{DRIVER}.coordinator": module("coordinator", VitaPowerRuntimeData=VitaPowerRuntimeData),
        }))
        self.setup = SimpleNamespace(data={"installation_mode": "guided"})

    def manager(self):
        manager = updater.ReleaseUpdater(self.hass, self.setup, "0.6.19b2")
        self.setup.runtime_data = {"release_updater": manager}
        return manager

    async def test_preview_and_explicit_confirmation_touch_only_renamed_entity(self):
        own = self.registry.rows[OWN]
        self.assertEqual(await updater.legacy_driver_update(self.hass), ENTITY)
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=OWN))
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable="update.alphaess_vitapower_modbus"))
        self.assertEqual(self.registry.writes, [])
        self.assertEqual(await updater.legacy_driver_update(self.hass, disable=ENTITY), ENTITY)
        self.assertIs(self.registry.rows[OWN], own)
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY, automatic=True))
        self.assertEqual(self.registry.writes, [(ENTITY, "user")])

    async def test_automatic_owner_persists_across_restart_and_upstream_version_change(self):
        self.states[ENTITY].state = "off"
        self.assertEqual(await updater.legacy_driver_update(self.hass, disable=ENTITY, automatic=True), ENTITY)
        self.entry.runtime_data = VitaPowerRuntimeData()
        self.attrs.update(latest_version="0.7.0", release_url=OLD_REPO + "/releases/tag/0.7.0")
        self.states[ENTITY].state = "on"
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [(ENTITY, "integration")])

    async def test_hacs_url_and_device_fallback(self):
        self.registry.rows[ENTITY] = Row(platform="hacs")
        self.attrs["release_url"] = OLD_REPO + "/releases/0.6.0"
        self.assertEqual(await updater.legacy_driver_update(self.hass), ENTITY)
        self.attrs["release_url"] = OLD_REPO
        self.assertEqual(await updater.legacy_driver_update(self.hass), ENTITY)
        del self.attrs["release_url"]
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.device.identifiers = {("hacs", OLD_ID)}
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.device.configuration_url = f"homeassistant://hacs/repository/{OLD_ID}"
        self.assertEqual(await updater.legacy_driver_update(self.hass), ENTITY)
        self.assertEqual(self.registry.writes, [])

    async def test_contradictory_url_never_uses_device_fallback(self):
        for url in (OLD_REPO + "-other", OLD_REPO + "/releases/tag/0.5.0",
                    OLD_REPO + "/releases/tag/0.6.0?query=x", OLD_REPO.replace("github.com", "github.com.invalid"),
                    "https://github.com/JA16122000/vitapower-emhass-nl", ""):
            with self.subTest(url=url), patch.dict(self.attrs, release_url=url):
                self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [])

    async def test_skip_ambiguous_or_nonmatching_registration(self):
        for row in (Row(unique_id="0000"), Row(platform="other"), Row(disabled_by="device"),
                    Row(disabled_by="user"), Row(entity_id="sensor.wrong")):
            self.registry.rows[ENTITY] = row
            self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.registry.rows[ENTITY] = Row()
        self.registry.rows["update.second"] = Row("update.second", platform="hacs")
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [])

    async def test_refuse_unsafe_or_missing_update_state(self):
        for change in ({"in_progress": True}, {"in_progress": 0}, {"in_progress": None},
                       {"auto_update": True}, {"auto_update": None}, {"update_percentage": 0},
                       {"installed_version": None}, {"restored": True}):
            with self.subTest(change=change), patch.dict(self.attrs, change):
                self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.states[ENTITY].state = "unavailable"
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.states.clear()
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [])

    async def test_no_runtime_ownership_or_incomplete_restart(self):
        for name, value in (("state", "setup_in_progress"), ("disabled_by", "user"),
                            ("runtime_data", None), ("runtime_data", SimpleNamespace())):
            with patch.object(self.entry, name, value):
                self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        with patch.object(self.const, "DRIVER_VERSION", "0.6.14"):
            self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        with patch.object(self.hass, "is_running", False):
            self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.entries.append(self.entry)
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.entries.clear()
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [])

    async def test_actual_changed_missing_or_original_driver_after_preview(self):
        self.assertEqual(await updater.legacy_driver_update(self.hass), ENTITY)
        (self.active / "local-edit.py").write_bytes(b"")
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        other = self.root / "alternate"
        other.mkdir()
        (other / "configuration.yaml").write_text("default_config:\n", encoding="utf-8")
        self.hass.config.path = lambda: str(other)
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        shutil.copytree(ROOT / "driver" / DRIVER, other / "custom_components" / DRIVER,
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [])

    async def test_recheck_permission_and_update_immediately_before_registry_write(self):
        self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY, ready=lambda: False))
        for mutate in (lambda: self.attrs.update(in_progress=True),
                       lambda: self.attrs.update(auto_update=True),
                       lambda: setattr(self.entry, "runtime_data", VitaPowerRuntimeData()),
                       lambda: self.registry.rows.update({ENTITY: Row()}),
                       lambda: self.registry.rows.pop(ENTITY)):
            async def during_check(fn, *args):
                result = await asyncio.to_thread(fn, *args)
                mutate()
                return result

            with patch.dict(self.attrs), patch.object(self.hass, "async_add_executor_job", during_check):
                self.assertIsNone(await updater.legacy_driver_update(self.hass, disable=ENTITY))
        self.assertEqual(self.registry.writes, [])

    async def test_two_concurrent_confirmations_make_one_registry_change(self):
        results = await asyncio.gather(*(updater.legacy_driver_update(self.hass, disable=ENTITY)
                                         for _ in range(2)))
        self.assertCountEqual(results, [ENTITY, None])
        self.assertEqual(self.registry.writes, [(ENTITY, "user")])

    async def test_scheduled_guard_persists_identity_once_without_automatic_updates(self):
        self.setup.data["auto_update_enabled"] = False
        manager = self.manager()
        with patch.object(manager, "check", new_callable=AsyncMock) as check:
            await manager.scheduled_check()
            check.assert_awaited_once()
        self.assertEqual(self.setup.data["legacy_update_guard"],
                         {"platform": "marketplace", "id": "onsmam-registry-id"})
        self.states.clear()  # Disabled entities no longer have a live state on restart.
        await self.manager().check_legacy_update()
        self.assertEqual(self.registry.writes, [(ENTITY, "integration")])

    async def test_guard_respects_user_reenable_even_after_restart(self):
        manager = self.manager()
        await manager.check_legacy_update()
        self.registry.rows[ENTITY] = Row()
        await manager.check_legacy_update()
        self.assertTrue(self.setup.data["legacy_update_guard"]["manual"])
        await self.manager().check_legacy_update()
        self.assertEqual(self.registry.writes, [(ENTITY, "integration")])
        self.assertEqual(await updater.legacy_driver_update(self.hass, disable=ENTITY), ENTITY)
        self.assertEqual(self.registry.writes[-1], (ENTITY, "user"))

    async def test_return_to_stock_restores_only_owned_row_even_after_rename(self):
        await self.manager().check_legacy_update()
        renamed = "update.original_driver"
        self.registry.rows[renamed] = replace(self.registry.rows.pop(ENTITY), entity_id=renamed)
        self.states.clear()
        del self.const.DRIVER_VERSION
        with patch.object(bundle, "check_guarded_driver", return_value="0.4.0 standaard"):
            await self.manager().check_legacy_update()
            await self.manager().check_legacy_update()
        self.assertIsNone(self.setup.data.get("legacy_update_guard"))
        self.assertEqual(self.registry.writes, [(ENTITY, "integration"), (renamed, None)])

    async def test_refuse_restore_after_replacement_manual_disable_or_incomplete_rollback(self):
        manager = self.manager()
        await manager.check_legacy_update()
        del self.const.DRIVER_VERSION
        original = self.registry.rows[ENTITY]
        with patch.object(bundle, "check_guarded_driver", return_value="0.4.0 standaard") as check:
            for change in ({"id": "other-id"}, {"disabled_by": "user"}, {"disabled_by": "device"}):
                self.registry.rows[ENTITY] = replace(original, **change)
                await manager.check_legacy_update()
            check.assert_not_called()
            self.registry.rows[ENTITY] = original
            check.return_value = "Onderbroken bewerking naar 0.4.0 standaard"
            await manager.check_legacy_update()
            check.assert_called_once()
        self.assertEqual(self.registry.writes, [(ENTITY, "integration")])

    async def test_unmanaged_monitor_and_busy_installer_never_make_changes(self):
        manager = self.manager()
        with patch.dict(self.setup.data, installation_mode="monitor"):
            await manager.check_legacy_update()
        for flag in ("busy", "restart_requested"):
            with patch.object(manager, flag, True):
                await manager.check_legacy_update()
        async with manager.lock:
            await manager.check_legacy_update()
        with patch.dict(self.setup.data, release_update_pending={"version": "0.6.19b2"}):
            await manager.check_legacy_update()
        with patch.object(self.setup, "runtime_data", None):
            await manager.check_legacy_update()
        self.assertEqual(self.registry.writes, [])
        self.assertNotIn("legacy_update_guard", self.setup.data)
        self.setup.data.update(installation_mode="monitor", read_only=True)
        await manager.check_legacy_update()
        self.assertEqual(self.registry.writes, [(ENTITY, "integration")])

    async def test_activation_interrupted_by_restart_cannot_claim_update(self):
        manager = self.manager()

        async def restart_during_check(fn, *args):
            result = await asyncio.to_thread(fn, *args)
            manager.restart_requested = True
            return result

        self.hass.async_add_executor_job = restart_during_check
        await manager.check_legacy_update()
        self.assertNotIn("legacy_update_guard", self.setup.data)
        self.assertEqual(self.registry.writes, [])
