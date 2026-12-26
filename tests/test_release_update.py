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


class Transactions(unittest.TestCase):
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
        disk = patch.object(updater, "disk_version", return_value="0.5.0b25")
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
        self.manager = self.manager_for("0.5.0b24")
        registry.async_get_entity_id.return_value = "update.marketplace_vitapower"
        self.addCleanup(lambda: setattr(registry.async_get_entity_id, "return_value", None))
        boundary = patch.dict(sys.modules, {"homeassistant.components": stubs["homeassistant.components"]})
        boundary.start()
        self.addCleanup(boundary.stop)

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
            manager.latest = release("0.5.0b25")
            manager.published_versions = {"0.5.0b25", "0.5.0b26"}
        manager.fetch_latest = fetch
        return manager

    async def test_compatible_upgrade_prepares_before_hold_and_verifies_after_one_restart(self):
        events = []
        self.disk.return_value = "0.5.0b24"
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
            second = self.manager_for("0.5.0b25")
            await second.check()
            verify.assert_called_once()
            second.validate.assert_awaited_once()
            self.assertEqual(events.count("restart"), 1)
            self.assertIsNone(second.pending)
            self.assertEqual(self.entry.data["release_update_applied"], "0.5.0b25")
            self.assertTrue(self.entry.data["release_update_resume"])

    async def test_incompatible_installer_uses_two_restart_boundaries_and_only_then_marks_applied(self):
        self.preview.return_value = None
        versions = iter(("0.5.0b24", "0.5.0b25", "0.5.0b25", "0.5.0b25"))
        with patch.object(updater, "disk_version", side_effect=lambda: next(versions)), \
             patch.object(updater, "apply_release", return_value={"changed": ["packages/control"], "driver_backup": "backup"}) as apply, \
             patch.object(updater, "verify_release") as verify:
            await self.manager.check()
            self.hass.services.async_call.assert_any_await("update", "install", {
                "entity_id": "update.marketplace_vitapower", "version": "0.5.0b25"}, blocking=True)
            self.assertEqual(self.entry.data["release_update_pending"]["stage"], "activate")
            self.assertNotIn("release_update_applied", self.entry.data)
            apply.assert_not_called()  # Changed installer must load first.
            self.hass.data = {}  # First actual HA restart.
            second = self.manager_for("0.5.0b25")
            await second.check()
            self.assertEqual(self.entry.data["release_update_pending"]["stage"], "verify")
            self.assertEqual(self.entry.data["driver_backup"], "backup")
            verify.assert_not_called()
            self.hass.data = {}  # Driver and package restart.
            third = self.manager_for("0.5.0b25")
            await third.check()
            verify.assert_called_once()
            self.assertIsNone(self.entry.data["release_update_pending"])
            self.assertEqual(self.entry.data["release_update_applied"], "0.5.0b25")
            self.assertTrue(self.entry.data["release_update_resume"])
            self.assertEqual(sum(call.args[:2] == ("homeassistant", "restart") for call in self.hass.services.async_call.await_args_list), 2)

    async def test_disabled_policy_network_failure_and_no_downgrade_never_disarm(self):
        self.entry.data["auto_update_enabled"] = False
        await self.manager.check()
        self.manager.release_control.assert_not_awaited()
        self.entry.data["auto_update_enabled"] = True
        self.manager.running_version = "0.5.0b26"
        await self.manager.check()
        self.manager.release_control.assert_not_awaited()
        self.manager.fetch_latest = AsyncMock(side_effect=ConnectionError("private detail"))
        await self.manager.check()
        self.manager.release_control.assert_not_awaited()
        self.assertNotIn("private detail", self.manager.error)

    async def test_discovery_warning_threshold_and_recovery(self):
        self.entry.data["release_update_applied"] = "0.5.0b25"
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
            self.manager.latest = release("0.5.0b25")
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
        self.disk.return_value = "0.5.0b24"
        self.hass.services.async_call.side_effect = TimeoutError("private URL")
        await self.manager.check()
        self.assertIsNone(self.manager.pending)
        self.assertIn("voorbereiding", self.manager.error)
        self.assertNotIn("private", self.manager.error)
        self.manager.release_control.assert_not_awaited()
        self.disk.return_value = "0.5.0b25"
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
            return "0.5.0b25"
        self.disk.side_effect = version
        await self.manager.check()
        self.assertIsNone(self.manager.pending)
        self.manager.release_control.assert_not_awaited()
        self.hass.services.async_call.assert_not_awaited()

    async def test_disabling_while_recovering_cancels_automatic_resume(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.0b25", "stage": "download", "resume": True}
        self.disk.return_value = "0.5.0b24"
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
            self.manager.latest = release("0.5.0b25")
        self.manager.fetch_latest = fetch
        with patch.object(updater, "disk_version", return_value="0.5.0b25"), \
             patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            first = asyncio.create_task(self.manager.check())
            await gate.wait()
            await self.manager.check()
            await first
        self.manager.release_control.assert_awaited_once()

    async def test_newer_published_component_finishes_an_older_held_transaction(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.0b25", "stage": "activate", "resume": True}
        manager = self.manager_for("0.5.0b26")
        with patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            await manager.check()
        self.assertEqual(self.entry.data["release_update_applied"], "0.5.0b26")
        self.assertIsNone(self.entry.data["release_update_pending"])
        self.hass.services.async_call.assert_not_awaited()

    async def test_different_disk_version_cannot_cause_a_restart_loop(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.0b26", "stage": "activate", "resume": True}
        with patch.object(updater, "disk_version", return_value="0.5.0b25"):
            await self.manager.check()
        self.assertIsNotNone(self.manager.error)
        self.hass.services.async_call.assert_not_awaited()

    async def test_published_repair_supersedes_a_held_release_without_arming(self):
        self.entry.data["release_update_pending"] = {"version": "0.5.0b24", "stage": "activate", "resume": True}
        with patch.object(updater, "disk_version", return_value="0.5.0b25"), \
             patch.object(updater, "apply_release", return_value={"changed": [], "driver_backup": None}), \
             patch.object(updater, "verify_release"):
            await self.manager.check()
        self.assertEqual(self.entry.data["release_update_pending"]["version"], "0.5.0b25")
        self.assertEqual(self.entry.data["release_update_pending"]["stage"], "activate")
        self.assertTrue(self.entry.data["release_update_pending"]["resume"])
        self.hass.services.async_call.assert_awaited_once_with("homeassistant", "restart", {}, blocking=True)
