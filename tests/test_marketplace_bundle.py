"""Offline regression tests for first installs, reconfiguration and conflicts."""
import hashlib
from io import BytesIO
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from maak_marktplaatspakket import TARGET, build

spec = importlib.util.spec_from_file_location("marketplace_bundle", ROOT / TARGET.parent / "marketplace_bundle.py")
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)


class MarketplaceBundle(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.cfg = self.root / "ha"
        self.cfg.mkdir()
        (self.cfg / "configuration.yaml").write_bytes(b"default_config:\n")
        self.driver = self.cfg / "custom_components" / bundle.DRIVER

    def test_reproducible_public_allowlist_and_notices(self):
        self.assertEqual(build(), (ROOT / TARGET).read_bytes())
        with ZipFile(BytesIO(build())) as z:
            names = z.namelist()
            self.assertIn("payload/driver/alphaess_modbus_vitapower/LICENTIE-UPSTREAM.txt", names)
            self.assertEqual(z.read("payload/vitapower-LICENSE.txt"), (ROOT / "LICENSE").read_bytes())
            self.assertIn("internal/installeren.py", names)
            self.assertIn("payload/planner/config.example.json", names)
            self.assertIn("payload/planner/appliance_forecast.py", names)
            self.assertIn("payload/" + bundle.START_BLUEPRINT, names)
            with self.assertRaises(ValueError):
                bundle._payload_name("blueprints/automation/elders/cyclusstart.yaml")
            self.assertNotIn("payload/planner/apparaten.json", names)
            self.assertNotIn("payload/planner/config.json", names)
            self.assertFalse(any("custom_components/" in s or "tests/" in s or s.endswith(".zip") for s in names))

    def test_monitor_then_guided_then_reinstall_and_driver_restore(self):
        before = bundle.preview_bundle(self.cfg)
        self.assertEqual(before["changed"], ["vitapower-monitor.yaml"])
        self.assertEqual(list(self.cfg.iterdir()), [self.cfg / "configuration.yaml"])
        bundle.install_bundle(self.cfg, expected=before["versions"])
        self.assertFalse((self.cfg / "packages").exists())
        self.assertFalse(self.driver.exists())
        self.assertNotIn("perform_action", (self.cfg / "vitapower-monitor.yaml").read_text(encoding="utf-8"))
        guided = bundle.preview_bundle(self.cfg, mode="guided")
        self.assertIn("packages/vitapower_control.yaml", guided["changed"])
        expected_paths = ["vitapower-dashboard.yaml", "www/vitapower-plan-card.js", "planner/emhass_plan.py",
                          "custom_templates/vp_meter.jinja", "vitapower/meters.yaml", "packages/vitapower_control.yaml"]
        def register():
            self.assertTrue(all((self.cfg / name).is_file() for name in expected_paths))
        result = bundle.install_bundle(self.cfg, mode="guided", expected=guided["versions"], after_install=register)
        self.assertEqual(guided, result)
        self.assertFalse(self.driver.exists())
        self.assertFalse(bundle.install_bundle(self.cfg, mode="guided")["changed"])
        self.assertEqual(bundle.check_guarded_driver(self.cfg), "afwezig")
        state, token, _ = bundle.install_guarded_driver(self.cfg, expected="afwezig")
        self.assertTrue(token)
        self.assertTrue(self.driver.is_dir())
        with self.assertRaisesRegex(ValueError, "sinds de controle"):
            bundle.install_guarded_driver(self.cfg, expected="afwezig")
        self.assertEqual(bundle.install_guarded_driver(self.cfg, expected=state), (state, None, None))
        self.assertEqual(bundle.install_guarded_driver(self.cfg, expected=state, restore_token=token)[0], "afwezig")

    def test_conflict_dry_run_preserves_local_values_and_prevents_partial_writes(self):
        private = self.cfg / "vitapower/meters.yaml"
        private.parent.mkdir()
        private.write_bytes(b"own settings")
        custom = self.cfg / "packages/vitapower_control.yaml"
        custom.parent.mkdir()
        custom.write_bytes(b"own controls")
        self.driver.mkdir(parents=True)
        (self.driver / "unknown.txt").write_bytes(b"custom driver")
        preview = bundle.preview_bundle(self.cfg, mode="guided")
        self.assertIn("vitapower/meters.yaml", preview["preserved"])
        self.assertEqual(preview["conflicts"], ["packages/vitapower_control.yaml"])
        with self.assertRaises(ValueError):
            bundle.install_bundle(self.cfg, mode="guided", expected=preview["versions"])
        self.assertFalse((self.cfg / "www").exists())
        with self.assertRaises(ValueError):
            bundle.install_guarded_driver(self.cfg)
        self.assertEqual((self.driver / "unknown.txt").read_bytes(), b"custom driver")
        self.assertEqual(custom.read_bytes(), b"own controls")
        self.assertEqual(private.read_bytes(), b"own settings")

    def test_interrupted_driver_operation_can_be_reviewed_and_resumed(self):
        rename = Path.rename
        def interrupt_swap(path, dest):
            if path.name == "gereed":
                raise KeyboardInterrupt()
            return rename(path, dest)
        with patch.object(Path, "rename", interrupt_swap), self.assertRaises(KeyboardInterrupt):
            bundle.install_guarded_driver(self.cfg, expected="afwezig")
        review = bundle.check_guarded_driver(self.cfg)
        self.assertIn("Onderbroken bewerking", review)
        with self.assertRaisesRegex(ValueError, "sinds de controle"):
            bundle.install_guarded_driver(self.cfg, expected="afwezig")
        state, backup, recovered = bundle.install_guarded_driver(self.cfg, expected=review)
        self.assertEqual(backup, recovered)
        self.assertIsNotNone(backup)
        self.assertEqual(bundle.install_guarded_driver(self.cfg, expected=state, restore_token=backup)[0], "afwezig")

    def test_stale_preview_or_callback_error_keeps_existing_installation(self):
        review = bundle.preview_bundle(self.cfg)
        (self.cfg / bundle.MONITOR).write_bytes(b"local dashboard")
        with self.assertRaises(ValueError):
            bundle.install_bundle(self.cfg, expected=review["versions"])
        (self.cfg / bundle.MONITOR).unlink()
        (self.cfg / "planner").mkdir()
        config = self.cfg / "planner/config.json"
        config.write_bytes(b"private planner settings")
        old = self.cfg / "driver/beheer.py"
        old.parent.mkdir()
        def fail_registration():
            self.assertTrue((self.cfg / "vitapower-dashboard.yaml").exists())
            raise RuntimeError("registration stopped")
        with self.assertRaisesRegex(RuntimeError, "registration stopped"):
            bundle.install_bundle(self.cfg, mode="guided", after_install=fail_registration)
        self.assertFalse((self.cfg / "vitapower-dashboard.yaml").exists())
        self.assertFalse(old.exists())
        self.assertEqual(config.read_bytes(), b"private planner settings")
        self.assertFalse((self.cfg / bundle.WORK / "pending").exists())

    def test_process_exit_before_and_during_registration(self):
        program = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("bundle", sys.argv[1])
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)
original = bundle._durable
def before_marker(path, data):
    if path.name == "complete" and sys.argv[3] == "before":
        os._exit(73)
    return original(path, data)
bundle._durable = before_marker
bundle.install_bundle(sys.argv[2], mode="guided", after_install=lambda: os._exit(74))
"""
        for moment, code in (("before", 73), ("during", 74)):
            with self.subTest(moment=moment):
                location = self.root / moment
                location.mkdir()
                (location / "configuration.yaml").write_bytes(b"default_config:\n")
                result = subprocess.run([sys.executable, "-c", program, bundle.__file__, str(location), moment],
                                        capture_output=True, timeout=90, check=False)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertTrue((location / bundle.WORK / "pending").is_dir())
                bundle.install_bundle(location)
                self.assertFalse((location / bundle.WORK / "pending").exists())
                self.assertEqual((location / "packages/vitapower_control.yaml").is_file(), moment == "during")
                self.assertTrue((location / bundle.MONITOR).is_file())

    def test_rollback_of_recognized_changed_file_and_external_edit(self):
        local = self.cfg / "www/vitapower-plan-card.js"
        local.parent.mkdir()
        local.write_bytes(b"previous release")
        with bundle._package() as package:
            package[2]["www/vitapower-plan-card.js"] = [hashlib.sha256(local.read_bytes()).hexdigest()]
            plan = bundle._inspect(self.cfg, package, "guided")
            work = self.cfg / bundle.WORK
            work.mkdir()
            external = self.cfg / "vitapower-dashboard.yaml"
            def fails_after_external_edit():
                external.write_bytes(b"changed by user")
                raise RuntimeError("interrupted")
            with self.assertRaisesRegex(ValueError, "Externe wijzigingen"):
                bundle._commit(self.cfg, work, package, plan, fails_after_external_edit)
        self.assertEqual(local.read_bytes(), b"previous release")
        self.assertEqual(external.read_bytes(), b"changed by user")
        self.assertFalse((self.cfg / "packages/vitapower_control.yaml").exists())

    def test_reject_redirected_zip_members_and_targets(self):
        invalid = self.root / "broken.zip"
        for name in ("payload/../oops", "/absolute", "payload/..\\outside", "payload/x/../../bad", "payload/Z:bad"):
            with self.subTest(name=name):
                with ZipFile(invalid, "w") as z:
                    regular = ZipInfo(name)
                    regular.external_attr = 0o100644 << 16
                    z.writestr(regular, "invalid")
                with patch.object(bundle, "ARCHIVE", invalid), self.assertRaises(ValueError):
                    bundle.preview_bundle(self.cfg)
        with ZipFile(invalid, "w") as z:
            link = ZipInfo("payload/vitapower-monitor.yaml")
            link.external_attr = 0o120777 << 16
            z.writestr(link, "outside")
        with patch.object(bundle, "ARCHIVE", invalid), self.assertRaises(ValueError):
            bundle.preview_bundle(self.cfg)
        outside = self.root / "outside"
        outside.mkdir()
        try:
            (self.cfg / "www").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Directory links unavailable")
        with self.assertRaises(ValueError):
            bundle.install_bundle(self.cfg, mode="guided")
        self.assertEqual(list(outside.iterdir()), [])
