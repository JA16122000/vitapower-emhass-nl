"""Release boundaries, opt-in policy and rollback against actual installer files."""
import asyncio
from hashlib import sha256
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/vitapower_setup"


def module(name, **values):
    obj = ModuleType(name)
    obj.__dict__.update(values)
    return obj


def load(name):
    package = "vp_release_tests"
    sys.modules.setdefault(package, module(package, __path__=[str(COMPONENT)]))
    spec = importlib.util.spec_from_file_location(package + "." + name, COMPONENT / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = obj
    spec.loader.exec_module(obj)
    return obj


files = load("release_files")
bundle = sys.modules["vp_release_tests.marketplace_bundle"]
registry = SimpleNamespace(async_get_entity_id=Mock(return_value=None))
notification = SimpleNamespace(async_create=Mock(), async_dismiss=Mock())
stubs = {
    "aiohttp": module("aiohttp", ClientError=ConnectionError, ClientResponseError=type("ClientResponseError", (ConnectionError,), {}), ClientTimeout=lambda **kw: kw),
    "homeassistant.config": module("homeassistant.config", async_check_ha_config_file=AsyncMock(return_value=None)),
    "homeassistant.const": module("homeassistant.const", EVENT_HOMEASSISTANT_STARTED="started"),
    "homeassistant.core": module("homeassistant.core", callback=lambda fn: fn),
    "homeassistant.exceptions": module("homeassistant.exceptions", HomeAssistantError=RuntimeError),
    "homeassistant.helpers": module("homeassistant.helpers", entity_registry=SimpleNamespace(async_get=lambda hass: registry)),
    "homeassistant.helpers.aiohttp_client": module("homeassistant.helpers.aiohttp_client", async_get_clientsession=Mock()),
    "homeassistant.helpers.event": module("homeassistant.helpers.event", async_track_time_interval=Mock()),
    "homeassistant.helpers.template": module("homeassistant.helpers.template", Template=Mock()),
    "homeassistant.components": module("homeassistant.components", persistent_notification=notification),
}
with patch.dict(sys.modules, stubs):
    updater = load("release_update")


def release(version, **extra):
    return {"tag_name": version, "published_at": "2026-12-06T00:00:00Z", "draft": False,
            "prerelease": "b" in version, **extra}


class Policy(unittest.TestCase):
    def test_graph_refresh_waits_for_core_to_load_the_matching_resource_url(self):
        revision="1234567890abcdef"
        url="/local/vitapower-plan-card.js?vp_rev="
        self.assertIsNone(updater.active_graph_revision(revision,[]))
        self.assertIsNone(updater.active_graph_revision(revision,[url+"old"]))
        self.assertIsNone(updater.active_graph_revision(revision,["/local/other.js?vp_rev="+revision]))
        self.assertEqual(updater.active_graph_revision(revision,[url+revision]),revision)
        self.assertEqual(updater.active_graph_revision(revision,[url+revision+"&owner_option=1#info"]),revision)

    def test_frontend_revision_uses_installed_bytes_and_handles_monitor_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.assertIsNone(updater.installed_graph_revision(root))
            (root/"www").mkdir()
            card=root/"www/vitapower-plan-card.js"
            card.write_bytes(b"previous graph")
            self.assertEqual(updater.installed_graph_revision(root),sha256(b"previous graph").hexdigest()[:16])
            card.write_bytes(b"current graph")
            self.assertEqual(updater.installed_graph_revision(root),sha256(b"current graph").hexdigest()[:16])

    def test_semantic_order_drafts_unpublished_and_stable_channel(self):
        rows = [release("0.5.0b9"), release("0.5.0b10"), release("0.4.0"), release("0.6.0", draft=True),
                release("0.7.0", published_at=None), release("../main"), release("0.5.1", prerelease=True)]
        self.assertEqual(updater.newest_release(rows[:-1], True)["tag_name"], "0.5.0b10")
        self.assertEqual(updater.newest_release(rows, False)["tag_name"], "0.4.0")
        self.assertGreater(updater.version_key("0.5.0"), updater.version_key("0.5.0b999"))
        self.assertIsNone(updater.version_key("main"))


    def test_calendar_order_and_separate_channels(self):
        keys = ["0.6.15", "2027.1.0b1", "2027.1.0b10", "2027.1.0", "2027.1.1",
                "2027.9.10", "2027.10.0", "2027.12.9", "2028.1.0b1", "2028.1.0"]
        self.assertEqual(sorted(reversed(keys), key=updater.version_key), keys)
        for invalid in ("2026.12.0", "2027.0.0", "2027.13.0", "2027.01.0", "2027.1.0b0",
                        "2027.1.0b", "2027.1.0.b1", "1" * 5000 + ".2.3"):
            self.assertIsNone(updater.version_key(invalid))
        rows = [release("2027.1.0"), release("2027.1.1b2"), release("2027.1.2b3", prerelease=False),
                release("2027.2.0", prerelease=True), release("2027.3.0", draft=True),
                release("2027.4.0rc1"), release("2028.1.0", prerelease=None)]
        self.assertEqual(updater.newest_release(rows)["tag_name"], "2027.1.0")
        self.assertEqual(updater.newest_release(rows, True)["tag_name"], "2027.1.1b2")
        self.assertIsNone(updater.newest_release(rows[1:]))
        self.assertEqual(updater.INTERVAL.total_seconds(), 300)


class Transactions(unittest.TestCase):
    def test_only_an_existing_module_revision_can_be_applied_live(self):
        config = sys.modules["vp_release_tests.marketplace_config"]
        old, new = "1234567890abcdef", "234567890abcdef0"
        url = f"{config.MODULE}?custom=1&vp_rev={old}#card"
        raw = "\ufefffrontend:\r\n  extra_module_url:\r\n    - " + url + "  # keep\r\n    - /local/custom.js\r\n"
        after = config._register_module(raw.removeprefix("\ufeff"), new)
        updated = ("\ufeff" + after).encode()
        change = config.module_revision_change
        self.assertEqual(change(raw.encode(), updated, old, new), (url, url.replace(old,new), old,new))
        for content in (updated + b"\n", updated.replace(b"custom=1", b"custom=2"),
                        updated.replace(b"keep", b"other"), updated[3:], updated + b"history:\n"):
            self.assertIsNone(change(raw.encode(), content, old, new))
        self.assertIsNone(change(raw.encode(), updated, new, old))
        for original in ("frontend:\n", raw + "    - " + url + "\n", raw.replace(old,"other"),
                         raw.replace(old,old+"&vp_rev="+old)):
            before = original.removeprefix("\ufeff")
            result = config._register_module(before,new)
            self.assertIsNone(change(before.encode(),result.encode(),old,new))

    def test_changed_installer_requires_restart_before_any_new_script_executes(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "changed.zip"
            bundle.running_installer()
            with ZipFile(bundle.ARCHIVE) as source, ZipFile(archive, "w") as target:
                for item in source.infolist():
                    data = source.read(item)
                    if item.filename == "payload/driver/nl/beheer.py":
                        data += b"\nraise AssertionError('unexpected new script')\n"
                    target.writestr(item, data)
            with patch.object(bundle, "ARCHIVE", archive), patch.object(bundle.runpy, "run_path") as run:
                self.assertIsNone(files.prepare_release(tmp, "guided"))
                with self.assertRaisesRegex(ValueError, "herstart"), bundle._package():
                    self.fail("New scripts ran before restart")
                run.assert_not_called()
        with patch.object(bundle, "_installer_modules", return_value=()):
            self.assertIsNone(files.prepare_release(tmp, "guided"))

    def test_modified_files_after_preview_block_prepared_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "configuration.yaml"
            config.write_bytes(b"default_config:\n")
            reviewed = files.prepare_release(root, "monitor")
            self.assertIsNotNone(reviewed)
            config.write_bytes(b"default_config:\n# changed\n")
            with self.assertRaisesRegex(ValueError, "gewijzigd"):
                files.apply_release(root, "monitor", lambda: None, reviewed)
            self.assertEqual(config.read_bytes(), b"default_config:\n# changed\n")
            self.assertFalse((root / "vitapower-monitor.yaml").exists())

    def test_compatible_package_must_match_the_preview_even_with_identical_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configuration.yaml").write_bytes(b"default_config:\n")
            reviewed = files.prepare_release(root, "monitor")
            self.assertIsNotNone(reviewed)
            changed = root / "replacement.zip"
            changed.write_bytes(bundle.ARCHIVE.read_bytes())
            with ZipFile(changed, "a") as archive:
                archive.comment = b"changed after preview"
            with patch.object(bundle, "ARCHIVE", changed):
                self.assertTrue(bundle.compatible_installer())
                with self.assertRaisesRegex(ValueError, "pakket is gewijzigd"):
                    files.apply_release(root, "monitor", lambda: None, reviewed)
            self.assertFalse((root / "vitapower-monitor.yaml").exists())

    def test_failed_validation_restores_configuration_and_all_owned_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = b"# private configuration\ndefault_config:\n"
            (root / "configuration.yaml").write_bytes(original)
            (root / "planner").mkdir()
            (root / "planner/config.json").write_bytes(b'{"private":"keep"}')
            # Monitor has no physical driver and exercises the complete config
            # registration + bundle rollback even on a first installation.
            def fail():
                self.assertNotEqual((root / "configuration.yaml").read_bytes(), original)
                raise ValueError("invalid HA config")
            with self.assertRaisesRegex(ValueError, "invalid HA config"):
                files.apply_release(root, "monitor", fail)
            self.assertEqual((root / "configuration.yaml").read_bytes(), original)
            self.assertFalse((root / "vitapower-monitor.yaml").exists())
            self.assertEqual((root / "planner/config.json").read_bytes(), b'{"private":"keep"}')
            files.apply_release(root, "monitor", lambda: None)
            files.verify_release(root, "monitor")

    def test_guided_updates_refuse_unguarded_or_unknown_driver_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configuration.yaml").write_text("default_config:\n")
            with self.assertRaisesRegex(ValueError, "bewaakte driver"):
                files.apply_release(root, "guided", lambda: None)
            self.assertFalse((root / "packages").exists())

    def test_catalogued_local_reference_guard_is_an_allowed_predecessor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configuration.yaml").write_text("default_config:\n")
            for label in ("0.4.0 referentie met beveiliging 1", "0.3.0 referentie met beveiliging 1"):
                with self.subTest(label=label), patch.object(files, "check_guarded_driver", return_value=label):
                    self.assertEqual(files.preview_release(root, "guided")[2], label)


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entry = SimpleNamespace(entry_id="test", data={"installation_mode": "guided", "auto_update_enabled": True},
                                     runtime_data={"hardware": {"writer_select": "select.real", "remote_active": "binary_sensor.real"}})
        self.hass = Mock(data={}, loop=asyncio.get_running_loop())
        self.hass.states.get.return_value = SimpleNamespace(state="off", attributes={})
        drivers = patch.object(updater, "release_driver", return_value="managed")
        self.driver_preflight = drivers.start()
        self.addCleanup(drivers.stop)
        disk = patch.object(updater, "disk_version", return_value="0.5.25")
        self.disk = disk.start()
        self.addCleanup(disk.stop)
        preview = patch.object(updater, "prepare_release", return_value=object())
        self.preview = preview.start()
        self.addCleanup(preview.stop)
        self.hass.states.is_state.side_effect = lambda entity, value: value == "on" or value == "Automatisch"
        self.hass.config.path.return_value = "/config"
        self.hass.config_entries.async_update_entry.side_effect = lambda entry, *, data: setattr(entry, "data", data)
        self.hass.services.async_call = AsyncMock()
        async def executor(fn, *args):
            return fn(*args)
        self.hass.async_add_executor_job = executor
        self.manager = self.manager_for("0.5.24")
        registry.async_get_entity_id.return_value = "update.marketplace_vitapower"
        self.addCleanup(lambda: setattr(registry.async_get_entity_id, "return_value", None))
        boundary = patch.dict(sys.modules, {"homeassistant.components": stubs["homeassistant.components"]})
        boundary.start()
        self.addCleanup(boundary.stop)

    def use_releases(self, *rows):
        self.manager.fetch_latest = updater.ReleaseUpdater.fetch_latest.__get__(self.manager)
        response = Mock()
        response.json = AsyncMock(return_value=list(rows))
        client = Mock()
        client.get.return_value = AsyncMock()
        client.get.return_value.__aenter__.return_value = response
        clients = patch.object(updater, "async_get_clientsession", return_value=client)
        clients.start()
        self.addCleanup(clients.stop)

    async def test_legacy_beta_setting_migrates_only_to_visibility(self):
        self.entry.data.update(auto_update_prereleases=True, release_update_applied="0.5.24")
        self.hass.is_running = False
        self.entry.async_on_unload = Mock()
        self.manager.start()
        self.assertTrue(self.manager.show_betas)
        self.assertFalse(self.entry.data["auto_update_prereleases"])
        self.use_releases(release("2027.1.0b1"), release("0.5.24"))
        await self.manager.check()
        await self.manager.check(install=True)
        self.assertEqual(self.manager.latest["tag_name"], "0.5.24")
        self.assertEqual(self.manager.beta_offer["tag_name"], "2027.1.0b1")
        self.manager.set_show_betas(False)
        self.assertIsNone(self.manager.beta_offer)
        self.assertFalse(await self.manager.install_beta("2027.1.0b1"))
        self.assertTrue(self.manager.enabled)
        self.hass.services.async_call.assert_not_awaited()
        self.manager.release_control.assert_not_awaited()
        self.entry.data.pop("auto_update_enabled")
        self.assertFalse(self.manager.enabled)

    async def test_stable_wins_even_when_a_newer_beta_is_visible(self):
        self.manager.set_show_betas(True)
        self.use_releases(release("0.5.25"), release("2027.1.0b2"))
        self.preview.return_value = None
        await self.manager.check()
        self.assertEqual(self.manager.pending["version"], "0.5.25")
        self.assertNotIn("confirmed_beta", self.manager.pending)

    async def test_0619_beta_requires_consent_and_survives_old_stable_after_restart(self):
        stable, candidate = "0.6.18", "0.6.19b1"
        self.entry.data.update(release_update_applied=stable, auto_update_enabled=True)
        self.disk.return_value = stable
        self.manager = self.manager_for(stable)
        self.use_releases(release(candidate), release(stable))
        await self.manager.check()
        self.assertIsNone(self.manager.beta_offer)
        self.assertFalse(await self.manager.install_beta(candidate))
        self.manager.set_show_betas(True)
        await self.manager.check()
        self.assertEqual(self.manager.beta_offer["tag_name"], candidate)
        self.hass.services.async_call.assert_not_awaited()
        self.manager.release_control.assert_not_awaited()

        events = []
        async def service(domain, action, data, **kwargs):
            events.append((domain, action))
            if action == "install":
                self.assertEqual(data["version"], candidate)
                self.disk.return_value = candidate
        self.hass.services.async_call.side_effect = service
        result = {"changed": ["driver/nl/vingerafdrukken.json"], "driver_backup": "beta-backup"}
        with patch.object(updater, "apply_release", return_value=result), patch.object(updater, "verify_release") as verify:
            self.assertTrue(await self.manager.install_beta(candidate))
            self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
            self.assertEqual(self.manager.pending["stage"], "verify")
            self.assertEqual(self.entry.data["release_update_applied"], stable)
            self.assertEqual(self.entry.data["driver_backup"], "beta-backup")
            verify.assert_not_called()
            self.hass.data = {}
            self.manager = self.manager_for(candidate)
            self.use_releases(release(candidate), release(stable))
            await self.manager.check()
            verify.assert_called_once()
            self.assertIsNone(self.manager.pending)
            self.assertEqual(self.entry.data["release_update_applied"], candidate)
            self.assertTrue(self.entry.data["release_update_resume"])
            self.manager.set_show_betas(False)
            await self.manager.check()
            await self.manager.check(install=True)
            self.assertIsNone(self.manager.pending)
            self.assertEqual(self.entry.data["release_update_applied"], candidate)
        self.assertEqual(events, [("update", "install"), ("homeassistant", "restart")])

    async def test_0619b1_to_b2_needs_new_consent_and_retains_the_driver_backup(self):
        previous, candidate = "0.6.19b1", "0.6.19b2"
        self.entry.data.update(release_update_applied=previous, driver_backup="b1-backup",
                               show_beta_releases=True, auto_update_enabled=True)
        self.disk.return_value = previous
        self.manager = self.manager_for(previous)
        rows = (release(previous), release("0.6.18"), release(candidate))
        self.use_releases(*rows)
        await self.manager.check()
        self.assertEqual(self.manager.beta_offer["tag_name"], candidate)
        self.assertFalse(await self.manager.install_beta(previous))
        self.hass.services.async_call.assert_not_awaited()
        self.manager.release_control.assert_not_awaited()

        # b2 changes the updater itself. Activate the unchanged driver and new
        # static help only after Core has loaded the new setup component.
        self.preview.return_value = None
        async def service(domain, action, data, **kwargs):
            if action == "install":
                self.assertEqual(data["version"], candidate)
                self.disk.return_value = candidate
        self.hass.services.async_call.side_effect = service
        result = {"changed": ["www/vitapower-hulp/index.html"], "driver_backup": None}
        with patch.object(updater, "apply_release", return_value=result) as apply, \
             patch.object(updater, "verify_release") as verify:
            self.assertTrue(await self.manager.install_beta(candidate))
            self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
            self.assertEqual(self.manager.pending["stage"], "activate")
            apply.assert_not_called()
            self.assertEqual(self.entry.data["release_update_applied"], previous)
            self.hass.data = {}
            self.manager = self.manager_for(candidate)
            self.use_releases(*rows)
            await self.manager.check()
            apply.assert_called_once()
            verify.assert_called_once()
            self.assertIsNone(self.manager.pending)
            self.assertIsNone(self.manager.beta_offer)
            self.assertEqual(self.entry.data["release_update_applied"], candidate)
            self.assertEqual(self.entry.data["driver_backup"], "b1-backup")
            self.assertTrue(self.entry.data["release_update_resume"])
        self.assertEqual([call.args[:2] for call in self.hass.services.async_call.await_args_list],
                         [("update", "install"), ("homeassistant", "restart")])

    async def test_0619b2_to_b3_needs_consent_before_combined_control_and_card_update(self):
        previous, candidate = "0.6.19b2", "0.6.19b3"
        self.entry.data.update(release_update_applied=previous, driver_backup="b1-backup",
                               show_beta_releases=True, auto_update_enabled=True)
        self.disk.return_value = previous
        self.manager = self.manager_for(previous)
        rows = (release("0.6.18"), release(previous), release(candidate))
        self.use_releases(*rows)
        await self.manager.check()
        self.assertEqual(self.manager.beta_offer["tag_name"], candidate)
        self.assertFalse(await self.manager.install_beta(previous))
        self.hass.services.async_call.assert_not_awaited()
        self.manager.release_control.assert_not_awaited()

        async def service(domain, action, data, **kwargs):
            if action == "install":
                self.assertEqual(data["version"], candidate)
                self.disk.return_value = candidate

        self.hass.services.async_call.side_effect = service
        result = {"changed": ["packages/vitapower_control.yaml", files.CARD_PATH], "driver_backup": None}
        with patch.object(updater, "apply_release", return_value=result) as apply, \
             patch.object(updater, "verify_release") as verify:
            self.assertTrue(await self.manager.install_beta(candidate))
            self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
            self.assertEqual(self.manager.pending["stage"], "verify")
            self.assertEqual(self.entry.data["release_update_applied"], previous)
            apply.assert_called_once()
            verify.assert_not_called()
            self.hass.data = {}
            self.manager = self.manager_for(candidate)
            self.use_releases(*rows)
            await self.manager.check()
            verify.assert_called_once()
            self.assertIsNone(self.manager.pending)
            self.assertIsNone(self.manager.beta_offer)
            self.assertEqual(self.entry.data["release_update_applied"], candidate)
            self.assertEqual(self.entry.data["driver_backup"], "b1-backup")
            self.assertTrue(self.entry.data["release_update_resume"])
        self.assertEqual([call.args[:2] for call in self.hass.services.async_call.await_args_list],
                         [("update", "install"), ("homeassistant", "restart")])

    async def test_0619b4_requires_own_consent_and_replaces_the_driver_backup_after_apply(self):
        candidate = "0.6.19b4"
        releases = tuple(map(release, ("0.6.18", "0.6.19b3", candidate, "0.6.19b2")))
        for previous in ("0.6.18", "0.6.19b1", "0.6.19b2", "0.6.19b3"):
            with self.subTest(previous=previous):
                self.entry.data = dict(installation_mode="guided", auto_update_enabled=True,
                                       show_beta_releases=True, release_update_applied=previous,
                                       driver_backup="earlier")
                self.hass.data = {}
                self.hass.services.async_call.reset_mock()
                # The updater module changed in b2. Older installations must
                # load it before switching the managed driver and dashboard.
                needs_installer_boot = previous in ("0.6.18", "0.6.19b1")
                self.preview.return_value = None if needs_installer_boot else object()
                self.disk.return_value = previous
                self.manager = self.manager_for(previous)
                self.use_releases(*releases)
                await self.manager.check()
                self.assertEqual(self.manager.beta_offer["tag_name"], candidate)
                self.assertFalse(await self.manager.install_beta("0.6.19b3"))
                self.hass.services.async_call.assert_not_awaited()
                self.manager.release_control.assert_not_awaited()

                async def service(domain, action, data, **kwargs):
                    if action == "install":
                        self.assertEqual(data["version"], candidate)
                        self.assertEqual(self.entry.data["driver_backup"], "earlier")
                        self.disk.return_value = candidate

                self.hass.services.async_call.side_effect = service
                changed = {"changed": ["driver/nl/vingerafdrukken.json", files.CARD_PATH],
                           "driver_backup": "before-b4"}
                with patch.object(updater, "apply_release", return_value=changed) as apply, \
                     patch.object(updater, "verify_release") as verify:
                    self.assertTrue(await self.manager.install_beta(candidate))
                    self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
                    if needs_installer_boot:
                        self.assertEqual(self.manager.pending["stage"], "activate")
                        self.assertEqual(self.entry.data["driver_backup"], "earlier")
                        apply.assert_not_called()
                        verify.assert_not_called()
                        self.hass.data = {}
                        self.manager = self.manager_for(candidate)
                        self.use_releases(*releases)
                        await self.manager.check()
                        self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
                    self.assertEqual(self.manager.pending["stage"], "verify")
                    self.assertEqual(self.entry.data["release_update_applied"], previous)
                    self.assertEqual(self.entry.data["driver_backup"], "before-b4")
                    apply.assert_called_once()
                    verify.assert_not_called()
                    self.hass.data = {}
                    self.manager = self.manager_for(candidate)
                    self.use_releases(*releases)
                    await self.manager.check()
                    verify.assert_called_once()
                    self.assertIsNone(self.manager.pending)
                    self.assertIsNone(self.manager.beta_offer)
                    self.assertEqual(self.entry.data["release_update_applied"], candidate)
                    self.assertTrue(self.entry.data["release_update_resume"])
                self.assertEqual([call.args[:2] for call in self.hass.services.async_call.await_args_list],
                                 [("update", "install")] + [("homeassistant", "restart")] * (2 if needs_installer_boot else 1))

    async def test_0619_beta_with_changed_installer_and_two_restarts(self):
        stable, candidate = "0.6.18", "0.6.19b2"
        self.entry.data.update(release_update_applied=stable, auto_update_enabled=True)
        self.disk.return_value = stable
        self.manager = self.manager_for(stable)
        self.use_releases(release(candidate), release(stable))
        await self.manager.check()
        self.assertIsNone(self.manager.beta_offer)
        self.assertFalse(await self.manager.install_beta(candidate))
        self.manager.set_show_betas(True)
        await self.manager.check()
        self.assertEqual(self.manager.beta_offer["tag_name"], candidate)
        self.hass.services.async_call.assert_not_awaited()
        self.manager.release_control.assert_not_awaited()

        self.preview.return_value = None
        events = []
        async def service(domain, action, data, **kwargs):
            events.append((domain, action))
            if action == "install":
                self.assertEqual(data["version"], candidate)
                self.disk.return_value = candidate
        self.hass.services.async_call.side_effect = service
        result = {"changed": ["driver/nl/vingerafdrukken.json"], "driver_backup": "beta-backup"}
        with patch.object(updater, "apply_release", return_value=result), patch.object(updater, "verify_release") as verify:
            self.assertTrue(await self.manager.install_beta(candidate))
            self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
            self.assertEqual(self.manager.pending["stage"], "activate")
            self.assertEqual(self.entry.data["release_update_applied"], stable)
            verify.assert_not_called()
            self.hass.data = {}
            self.manager = self.manager_for(candidate)
            self.use_releases(release(candidate), release(stable))
            await self.manager.check()
            self.assertEqual(self.manager.pending["confirmed_beta"], candidate)
            self.assertEqual(self.manager.pending["stage"], "verify")
            self.assertEqual(self.entry.data["release_update_applied"], stable)
            self.assertEqual(self.entry.data["driver_backup"], "beta-backup")
            verify.assert_not_called()
            self.hass.data = {}
            self.manager = self.manager_for(candidate)
            self.use_releases(release(candidate), release(stable))
            await self.manager.check()
            verify.assert_called_once()
            self.assertIsNone(self.manager.pending)
            self.assertEqual(self.entry.data["release_update_applied"], candidate)
            self.assertTrue(self.entry.data["release_update_resume"])
            self.manager.set_show_betas(False)
            await self.manager.check()
            await self.manager.check(install=True)
            self.assertIsNone(self.manager.pending)
            self.assertEqual(self.entry.data["release_update_applied"], candidate)
        self.assertEqual(events, [("update", "install"), ("homeassistant", "restart"), ("homeassistant", "restart")])

    async def test_beta_is_pinned_and_continues_only_that_transaction_after_restart(self):
        self.entry.data.update(show_beta_releases=True, auto_update_enabled=False, release_update_applied="0.5.24")
        target = "2027.1.0b1"
        self.use_releases(release("0.5.24"), release(target))
        await self.manager.check()
        self.assertFalse(await self.manager.install_beta("2027.1.0b2"))
        self.hass.services.async_call.assert_not_awaited()
        self.preview.return_value = None
        with patch.object(updater, "disk_version", side_effect=["0.5.24", target, target, target]):
            self.assertTrue(await self.manager.install_beta(target))
        self.hass.services.async_call.assert_any_await("update", "install", {
            "entity_id": "update.marketplace_vitapower", "version": target}, blocking=True)
        self.assertEqual(self.manager.pending["confirmed_beta"], target)
        after = self.manager_for(target)
        async def new_release():
            after.latest = release("0.5.24")
            after.beta = release("2027.1.0b2")
        after.fetch_latest = new_release
        with patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            await after.check()
        self.assertFalse(after.pending)
        self.assertEqual(self.entry.data["release_update_applied"], target)
        self.assertEqual(after.beta_offer["tag_name"], "2027.1.0b2")
        self.entry.data["auto_update_enabled"] = True
        await after.check()
        self.assertFalse(after.pending)
        self.assertFalse(await after.install_beta(target))

    async def test_confirmation_is_invalid_after_publication_changes(self):
        self.entry.data.update(show_beta_releases=True)
        for row in (release("2027.1.0b2"), release("2027.1.0"), release("2027.1.0b1", draft=True),
                    release("2027.1.0b1", prerelease=False)):
            self.manager.beta = release("2027.1.0b1")
            self.manager.latest = release("0.5.24")
            self.use_releases(release("0.5.24"), row)
            self.assertFalse(await self.manager.install_beta("2027.1.0b1"))
        self.manager.release_control.assert_not_awaited()
        self.hass.services.async_call.assert_not_awaited()

    async def test_beta_without_matching_approval_cannot_resume_or_download(self):
        for stage in ("download", "activate", "verify"):
            self.entry.data["release_update_pending"] = {
                "version": "2027.1.0b2", "stage": stage, "confirmed_beta": "2027.1.0b1"}
            await self.manager.check()
            self.assertIsNotNone(self.manager.error)
        self.manager.release_control.assert_not_awaited()
        self.hass.services.async_call.assert_not_awaited()

    async def test_stable_supersedes_installed_beta_and_calendar_preview_runs(self):
        to_stable = [(old, "0.6.19") for old in ("0.6.18", "0.6.19b1", "0.6.19b2", "0.6.19b3", "0.6.19b4")]
        for old, new in (*to_stable, ("0.6.19", "0.6.20"), ("0.6.15", "2027.1.0"), ("2027.1.0b10", "2027.1.0"),
                         ("2027.9.3", "2027.10.0"), ("2027.12.7", "2028.1.0")):
            self.entry.data.update(release_update_applied=old, release_update_pending=None)
            self.manager = self.manager_for(old)
            self.use_releases(release(new), release(new + "b10"))
            self.disk.return_value = new
            self.preview.reset_mock()
            self.preview.return_value = None
            await self.manager.check()
            self.preview.assert_called_once()
            self.assertEqual(self.manager.pending["version"], new)

    async def test_no_repeat_of_a_fresh_install_or_incomplete_setup(self):
        self.manager.running_version = "0.5.25"
        with patch.object(updater, "verify_release", side_effect=ValueError("incomplete")):
            await self.manager.check()
        self.assertNotIn("release_update_applied", self.entry.data)
        with patch.object(updater, "verify_release") as verify:
            await self.manager.check()
            verify.assert_called_once()
        self.assertEqual(self.entry.data.pop("release_update_applied"), "0.5.25")
        self.manager.running_version = "0.5.24"
        self.entry.data.pop("installation_mode")
        await self.manager.check()
        self.hass.services.async_call.assert_not_awaited()
        self.manager.release_control.assert_not_awaited()

    async def test_manual_beta_not_replaced_by_stable_during_restart_when_auto_is_off(self):
        target = "2027.1.0b1"
        self.entry.data.update(auto_update_enabled=False, release_update_pending={
            "stage": "verify", "version": target, "confirmed_beta": target, "resume": False})
        self.manager.running_version = target
        self.use_releases(release("2027.1.0"), release(target))
        with patch.object(updater, "verify_release") as verify:
            await self.manager.check()
            verify.assert_called_once()
        self.assertEqual(self.entry.data["release_update_applied"], target)
        self.hass.services.async_call.assert_not_awaited()

    async def test_many_newer_betas_do_not_hide_stable_release(self):
        rows = [release(f"2027.1.0b{n}") for n in range(1, 31)]
        response = Mock()
        response.json = AsyncMock(side_effect=[rows, release("0.6.15")])
        client = Mock()
        client.get.return_value = AsyncMock()
        client.get.return_value.__aenter__.return_value = response
        with patch.object(updater, "async_get_clientsession", return_value=client):
            await updater.ReleaseUpdater.fetch_latest(self.manager)
        self.assertEqual(self.manager.latest["tag_name"], "0.6.15")
        self.assertEqual(self.manager.beta["tag_name"], "2027.1.0b30")
        self.assertTrue(client.get.call_args.args[0].endswith("/releases/latest"))

    def module_fixture(self):
        old, new = "1234567890abcdef", "234567890abcdef0"
        previous = f"{updater.MODULE}?custom=1&vp_rev={old}"
        desired = previous.replace(old,new)
        result = {"driver_backup": None, "changed": [updater.CARD_PATH, updater.CONFIG,
                  "www/vitapower-hulp/index.html"], "module_change": (previous,desired,old,new)}
        self.entry.runtime_data["frontend_revision"] = old
        urls = {previous, "/local/other.js"}
        self.hass.data["urls"] = SimpleNamespace(urls=urls)
        frontend = SimpleNamespace(DATA_EXTRA_MODULE_URL="urls",
                                   remove_extra_js_url=lambda h,u: urls.remove(u),
                                   add_extra_js_url=lambda h,u: urls.add(u))
        self.enterContext(patch.object(stubs["homeassistant.components"], "frontend", frontend, create=True))
        return result, urls, frontend

    async def test_same_boot_docs_and_card_still_verify_before_resume(self):
        result, urls, _ = self.module_fixture()
        previous, desired, old, new = result["module_change"]
        self.entry.data["release_update_pending"] = {"version": "0.5.25", "stage": "activate", "resume": True}
        after = self.manager_for("0.5.25")
        with patch.object(updater, "apply_release", return_value=result), patch.object(updater, "verify_release") as verify:
            await after.check()
            verify.assert_called_once()
        after.validate.assert_awaited_once()
        self.hass.services.async_call.assert_not_awaited()
        self.assertEqual(urls, {desired, "/local/other.js"})
        self.assertEqual(self.entry.runtime_data["frontend_revision"],new)
        self.assertEqual(self.entry.data["release_update_applied"], "0.5.25")
        self.assertIsNone(after.pending)
        self.assertTrue(self.entry.data["release_update_resume"])

    async def test_docs_only_after_installer_restart_needs_no_second_boot(self):
        self.preview.return_value = None
        with patch.object(updater, "apply_release", return_value={
                "driver_backup":None, "changed":["www/vitapower-hulp/index.html"]}), \
             patch.object(updater, "verify_release") as verify:
            await self.manager.check()
            verify.assert_not_called()
            self.hass.data = {}
            await self.manager_for("0.5.25").check()
            verify.assert_called_once()
        self.hass.services.async_call.assert_awaited_once_with("homeassistant", "restart", {}, blocking=True)
        self.assertEqual(self.entry.data["release_update_applied"], "0.5.25")

    async def test_live_update_rejects_unrelated_changes_or_ambiguous_module(self):
        result, urls, frontend = self.module_fixture()
        for other in ("packages/vitapower_control.yaml", "custom_templates/vitapower_control.jinja",
                      "custom_components/alphaess_modbus_vitapower", "www/unrelated.js", "unknown"):
            self.assertFalse(self.manager.activate_static_files(dict(result,changed=result["changed"]+[other])))
        self.assertFalse(self.manager.activate_static_files(dict(result,driver_backup="id")))
        self.assertFalse(self.manager.activate_static_files(dict(result,module_change=None)))
        self.assertFalse(self.manager.activate_static_files(dict(result,changed=[updater.CONFIG])))
        self.assertFalse(self.manager.activate_static_files(dict(result,changed=[updater.CARD_PATH])))
        previous, desired, old, new = result["module_change"]
        urls.add(desired)
        self.assertFalse(self.manager.activate_static_files(result))
        urls.remove(previous)
        self.assertFalse(self.manager.activate_static_files(result))
        self.assertEqual(self.entry.runtime_data["frontend_revision"],old)

    async def test_failed_module_registration_keeps_restart_and_verification_boundary(self):
        result, urls, frontend = self.module_fixture()
        frontend.add_extra_js_url = Mock(side_effect=RuntimeError("unsupported"))
        self.entry.data["release_update_pending"] = {"version": "0.5.25", "stage": "activate", "resume": True}
        after = self.manager_for("0.5.25")
        with patch.object(updater, "apply_release", return_value=result), patch.object(updater, "verify_release") as verify:
            await after.check()
            verify.assert_not_called()
        self.hass.services.async_call.assert_awaited_once_with("homeassistant", "restart", {}, blocking=True)
        self.assertEqual(after.pending["stage"], "verify")
        self.assertNotIn("release_update_applied", self.entry.data)
        self.assertEqual(self.entry.runtime_data["frontend_revision"], result["module_change"][2])

    async def test_startup_listener_has_one_owner_until_unload(self):
        # Core emits started once. A self-removing listener must not also be
        # unsubscribed by entry unload after startup.
        self.hass.is_running = False
        self.entry.async_on_unload = Mock()
        self.manager.start()
        self.hass.bus.async_listen.assert_called_once_with("started", self.manager.schedule)
        self.hass.bus.async_listen_once.assert_not_called()
        self.entry.async_on_unload.assert_any_call(self.hass.bus.async_listen.return_value)

    async def test_incomplete_setup_does_not_lock_wizard_or_disarm(self):
        self.hass.states.get.return_value = None
        await self.manager.check(install=True)
        self.assertIsNone(self.manager.pending)
        self.assertIn("installatiehulp", self.manager.error)
        self.driver_preflight.assert_not_called()
        self.manager.release_control.assert_not_awaited()
        self.hass.states.get.return_value = SimpleNamespace(state="off", attributes={})
        self.driver_preflight.side_effect = ValueError("private folder")
        await self.manager.check()
        self.assertIsNone(self.manager.pending)
        self.assertIn("installatiehulp", self.manager.error)
        self.assertNotIn("private", self.manager.error)
        self.manager.release_control.assert_not_awaited()
        self.hass.services.async_call.assert_not_awaited()

    async def test_preflight_leaves_monitor_independent_of_battery(self):
        self.entry.data["installation_mode"] = "monitor"
        self.hass.states.get.return_value = None
        await self.manager.check_setup()
        self.driver_preflight.assert_not_called()

    async def test_resume_waits_for_pending_helper_changes(self):
        self.entry.data.update(release_update_resume=True, pending_helpers={"local": 1200})
        await updater.ReleaseUpdater.maybe_resume(self.manager)
        self.hass.services.async_call.assert_not_awaited()
        self.assertTrue(self.entry.data["release_update_resume"])

    def manager_for(self, version):
        manager = updater.ReleaseUpdater(self.hass, self.entry, version)
        manager.release_control = AsyncMock()
        manager.validate = AsyncMock()
        manager.maybe_resume = AsyncMock()
        async def fetch():
            manager.latest = release("0.5.25")
            manager.published_versions = {"0.5.25", "0.5.26"}
        manager.fetch_latest = fetch
        return manager

    async def test_compatible_upgrade_prepares_before_hold_and_verifies_after_one_restart(self):
        events = []
        self.disk.return_value = "0.5.24"
        reviewed = object()
        async def service(domain, action, data, **kwargs):
            events.append(action)
            if action == "install":
                self.assertIsNone(self.manager.pending)
                self.disk.return_value = data["version"]
        self.hass.services.async_call.side_effect = service
        def preview(root, mode):
            events.append("preview")
            self.assertIsNone(self.manager.pending)
            return reviewed
        self.preview.side_effect = preview
        self.manager.release_control.side_effect = lambda: events.append("release")
        def apply(root, mode, validate, expected):
            self.assertIs(expected, reviewed)
            events.append("apply")
            return {"changed": ["packages/control"], "driver_backup": "backup"}
        with patch.object(updater, "apply_release", side_effect=apply), patch.object(updater, "verify_release") as verify:
            await self.manager.check()
            self.assertEqual(events, ["install", "preview", "release", "apply", "restart"])
            self.assertEqual(self.manager.pending["stage"], "verify")
            self.assertNotIn("release_update_applied", self.entry.data)
            self.assertEqual(self.entry.data["driver_backup"], "backup")
            verify.assert_not_called()
            self.hass.data = {}
            second = self.manager_for("0.5.25")
            await second.check()
            verify.assert_called_once()
            second.validate.assert_awaited_once()
            self.assertEqual(events.count("restart"), 1)
            self.assertIsNone(second.pending)
            self.assertEqual(self.entry.data["release_update_applied"], "0.5.25")
            self.assertTrue(self.entry.data["release_update_resume"])

    async def test_incompatible_installer_uses_two_restart_boundaries_and_only_then_marks_applied(self):
        self.preview.return_value = None
        versions = iter(("0.5.24", "0.5.25", "0.5.25", "0.5.25"))
        with patch.object(updater, "disk_version", side_effect=lambda: next(versions)), \
             patch.object(updater, "apply_release", return_value={"changed": ["packages/control"], "driver_backup": "backup"}) as apply, \
             patch.object(updater, "verify_release") as verify:
            await self.manager.check()
            self.hass.services.async_call.assert_any_await("update", "install", {
                "entity_id": "update.marketplace_vitapower", "version": "0.5.25"}, blocking=True)
            self.assertEqual(self.entry.data["release_update_pending"]["stage"], "activate")
            self.assertNotIn("release_update_applied", self.entry.data)
            apply.assert_not_called()  # Changed installer must load first.
            self.hass.data = {}  # First actual HA restart.
            second = self.manager_for("0.5.25")
            await second.check()
            self.assertEqual(self.entry.data["release_update_pending"]["stage"], "verify")
            self.assertEqual(self.entry.data["driver_backup"], "backup")
            verify.assert_not_called()
            self.hass.data = {}  # Driver and package restart.
            third = self.manager_for("0.5.25")
            await third.check()
            verify.assert_called_once()
            self.assertIsNone(self.entry.data["release_update_pending"])
            self.assertEqual(self.entry.data["release_update_applied"], "0.5.25")
            self.assertTrue(self.entry.data["release_update_resume"])
            self.assertEqual(sum(call.args[:2] == ("homeassistant", "restart") for call in self.hass.services.async_call.await_args_list), 2)

    async def test_disabled_policy_network_failure_and_no_downgrade_never_disarm(self):
        self.entry.data["auto_update_enabled"] = False
        await self.manager.check()
        self.manager.release_control.assert_not_awaited()
        self.entry.data["auto_update_enabled"] = True
        self.manager.running_version = "0.5.26"
        await self.manager.check()
        self.manager.release_control.assert_not_awaited()
        self.manager.fetch_latest = AsyncMock(side_effect=ConnectionError("private detail"))
        await self.manager.check()
        self.manager.release_control.assert_not_awaited()
        self.assertNotIn("private detail", self.manager.error)

    async def test_discovery_warning_threshold_and_recovery(self):
        self.entry.data["release_update_applied"] = "0.5.25"
        notification.async_create.reset_mock()
        notification.async_dismiss.reset_mock()
        self.manager.fetch_latest = AsyncMock(side_effect=TimeoutError("private URL"))
        for count in (1, 2):
            await self.manager.check()
            self.assertEqual(self.manager.check_failures, count)
            notification.async_create.assert_not_called()
        await self.manager.check()
        self.assertEqual(self.manager.check_failures, 3)
        notification.async_create.assert_called_once()
        self.assertEqual(notification.async_create.call_args.args[-1], updater.DOMAIN + "_check")
        self.assertNotIn("private URL", self.manager.error)
        self.manager.release_control.assert_not_awaited()
        async def recover():
            self.manager.latest = release("0.5.25")
        self.manager.fetch_latest = recover
        await self.manager.check()
        self.assertEqual(self.manager.check_failures, 0)
        self.assertIsNone(self.manager.error)
        notification.async_dismiss.assert_any_call(self.hass, updater.DOMAIN + "_check")
        notification.async_dismiss.assert_any_call(self.hass, updater.DOMAIN + "_update")
        self.manager.release_control.assert_not_awaited()

    async def test_installation_failure_is_immediate_and_private(self):
        notification.async_create.reset_mock()
        self.manager.release_control.side_effect = ValueError("private config")
        await self.manager.check()
        notification.async_create.assert_called_once()
        self.assertEqual(notification.async_create.call_args.args[-1], updater.DOMAIN + "_update")
        self.assertIn("activate", self.manager.error)
        self.assertNotIn("private config", self.manager.error)
        self.assertIsNotNone(self.entry.data["release_update_pending"])

    async def test_preparation_errors_leave_control_and_profile_alone(self):
        self.disk.return_value = "0.5.24"
        self.hass.services.async_call.side_effect = TimeoutError("private URL")
        await self.manager.check()
        self.assertIsNone(self.manager.pending)
        self.assertIn("voorbereiding", self.manager.error)
        self.assertNotIn("private", self.manager.error)
        self.manager.release_control.assert_not_awaited()
        self.disk.return_value = "0.5.25"
        self.preview.side_effect = ValueError("private config")
        await self.manager.check()
        self.assertIsNone(self.manager.pending)
        self.assertIn("voorbereiding", self.manager.error)
        self.assertNotIn("private", self.manager.error)
        self.manager.release_control.assert_not_awaited()
        self.assertFalse(self.manager.restart_requested)

    async def test_disabling_during_preparation_never_disarms(self):
        def version():
            if self.preview.called:
                self.entry.data.update(auto_update_enabled=False)
            return "0.5.25"
        self.disk.side_effect = version
        await self.manager.check()
        self.assertIsNone(self.manager.pending)
        self.manager.release_control.assert_not_awaited()
        self.hass.services.async_call.assert_not_awaited()

    async def test_disabling_while_recovering_cancels_automatic_resume(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.25", "stage": "download", "resume": True}
        self.disk.return_value = "0.5.24"
        async def service(domain, action, data, **kwargs):
            if action == "install":
                self.disk.return_value = data["version"]
                await self.manager.set_enabled(False)
        self.hass.services.async_call.side_effect = service
        await self.manager.check()
        self.assertEqual(self.manager.pending["stage"], "activate")
        self.assertFalse(self.manager.pending["resume"])

    async def test_unconfirmed_physical_release_blocks_changes_and_keeps_hold(self):
        self.manager.release_control.side_effect = ValueError("not released")
        with patch.object(updater, "apply_release") as apply:
            await self.manager.check()
            apply.assert_not_called()
        self.hass.services.async_call.assert_not_awaited()
        self.assertIsNotNone(self.entry.data.get("release_update_pending"))
        self.assertNotIn("release_update_applied", self.entry.data)

    async def test_parallel_checks_cannot_install_twice(self):
        gate = asyncio.Event()
        async def fetch():
            gate.set()
            await asyncio.sleep(0.01)
            self.manager.latest = release("0.5.25")
        self.manager.fetch_latest = fetch
        with patch.object(updater, "disk_version", return_value="0.5.25"), \
             patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            first = asyncio.create_task(self.manager.check())
            await gate.wait()
            await self.manager.check()
            await first
        self.manager.release_control.assert_awaited_once()

    async def test_newer_published_component_finishes_an_older_held_transaction(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.25", "stage": "activate", "resume": True}
        manager = self.manager_for("0.5.26")
        with patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            await manager.check()
        self.assertEqual(self.entry.data["release_update_applied"], "0.5.26")
        self.assertIsNone(self.entry.data["release_update_pending"])
        self.hass.services.async_call.assert_not_awaited()

    async def test_different_disk_version_cannot_cause_a_restart_loop(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.26", "stage": "activate", "resume": True}
        with patch.object(updater, "disk_version", return_value="0.5.25"):
            await self.manager.check()
        self.assertIsNotNone(self.manager.error)
        self.hass.services.async_call.assert_not_awaited()

    async def test_published_repair_supersedes_a_held_release_without_arming(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.24", "stage": "activate", "resume": True}
        with patch.object(updater, "disk_version", return_value="0.5.25"), \
             patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            await self.manager.check()
        self.assertEqual(self.entry.data["release_update_pending"]["version"], "0.5.25")
        self.assertEqual(self.entry.data["release_update_pending"]["stage"], "activate")
        self.assertTrue(self.entry.data["release_update_pending"]["resume"])
        self.hass.services.async_call.assert_awaited_once_with("homeassistant", "restart", {}, blocking=True)
