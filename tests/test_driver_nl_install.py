"""Exercise the two separate staged drivers and the one live integration domain."""
import hashlib
from importlib import import_module
from io import BytesIO
import json
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from installeren import DRIVER_NL, driver_files, files
from maak_marktplaatspakket import build

DOMAIN = DRIVER_NL.name
LEGACY = ROOT / "driver"
NL = ROOT / "driver_nl"


def release_modules():
    """Load the actual offline transaction modules without starting Home Assistant."""
    package = ModuleType("vp_driver_line_test")
    package.__path__ = [str(ROOT / "custom_components/vitapower_setup")]
    with patch.dict(sys.modules, {package.__name__: package}):
        bundle = import_module(package.__name__ + ".marketplace_bundle")
        release = import_module(package.__name__ + ".release_files")
    return bundle, release


class DriverMigration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "config"
        self.config.mkdir()
        (self.config / "configuration.yaml").write_bytes(b"default_config:\n")
        self.target = self.config / "custom_components" / DOMAIN
        self.old = runpy.run_path(str(LEGACY / "beheer.py"))
        self.nl = runpy.run_path(str(NL / "beheer.py"))

    def test_distinct_sources_and_inert_distributions(self):
        copies = files(ROOT)
        mapped = {target.as_posix(): source for source, target in copies}
        self.assertEqual(len(mapped), len(copies))
        self.assertFalse(any(name.startswith(f"custom_components/{DOMAIN}/") for name in mapped))
        with ZipFile(BytesIO(build())) as bundle:
            for prefix, source, manager in (("driver", LEGACY, self.old), ("driver/nl", NL, self.nl)):
                manifest = manager["fingerprints"]()[manager["GUARDED"]]
                for name, digest in manifest.items():
                    relative = f"{prefix}/{DOMAIN}/{name}"
                    self.assertEqual(mapped[relative], source / DOMAIN / name)
                    self.assertEqual(hashlib.sha256(bundle.read("payload/" + relative)).hexdigest(), digest)
                for name in ("beheer.py", "vingerafdrukken.json"):
                    self.assertEqual(bundle.read(f"payload/{prefix}/{name}"), (source / name).read_bytes())
        self.assertTrue(self.nl["GUARDED"].startswith("VitaPower NL "))
        self.assertNotIn(self.nl["GUARDED"], self.old["fingerprints"]())
        self.assertEqual((NL / DOMAIN / "LICENTIE-UPSTREAM.txt").read_bytes(),
                         (LEGACY / DOMAIN / "LICENTIE-UPSTREAM.txt").read_bytes())
        self.assertIn("https://github.com/onsmam/HA-Alphaess-vitapower/tree/",
                      (NL / DOMAIN / "WIJZIGINGEN.txt").read_text(encoding="utf-8"))

    def test_previous_release_and_complete_history_stay_recognizable(self):
        prefix = "driver/nl/" + DOMAIN + "/"
        catalogue = self.nl["fingerprints"]()
        previous = json.loads((ROOT / "tools/distributie-0.6.18.json").read_bytes())
        previous_driver = {name.removeprefix(prefix): digest for name, digest in previous.items()
                           if name.startswith(prefix)}
        self.assertGreater(len(previous_driver), 20)
        self.assertEqual(catalogue["VitaPower NL 0.6.18 met opstartbeveiliging 1"], previous_driver)
        self.assertEqual(self.nl["GUARDED"], "VitaPower NL 0.6.19 met opstartbeveiliging 1")
        for package in ("0.6.19b1", "0.6.19b2", "0.6.19b3", "0.6.19b4"):
            with self.subTest(package=package):
                sent = json.loads((ROOT / f"tools/distributie-{package}.json").read_bytes())
                driver = {name.removeprefix(prefix): digest for name, digest in sent.items()
                          if name.startswith(prefix)}
                version = "0.6.19b4" if package == "0.6.19b4" else "0.6.19b1"
                self.assertEqual(driver, catalogue[f"VitaPower NL {version} met opstartbeveiliging 1"])
                self.assertNotEqual(driver, catalogue[self.nl["GUARDED"]])
        self.assertEqual(set(catalogue[self.nl["GUARDED"]]) - set(previous_driver),
                         {"extra_registers.py", "register_entities.py", "register_codes.py", "practice.py"})
        # Four packages used the same managed 0.6.14 driver.
        for version in ("0.6.14", "0.6.15", "0.6.16", "0.6.17"):
            with self.subTest(package=version):
                original = json.loads((ROOT / f"tools/distributie-{version}.json").read_bytes())
                driver = {name.removeprefix(prefix): digest for name, digest in original.items()
                          if name.startswith(prefix)}
                self.assertGreater(len(driver), 20)
                self.assertEqual(catalogue["VitaPower NL 0.6.14 met opstartbeveiliging 1"], driver)
        # Both 0.6.12 and 0.6.13 shipped exactly this managed NL driver.
        previous_nl = json.loads((ROOT / "tools/distributie-0.6.12.json").read_bytes())
        nl_prefix = "driver/nl/" + DOMAIN + "/"
        nl_files = {name.removeprefix(nl_prefix): digest for name, digest in previous_nl.items()
                    if name.startswith(nl_prefix)}
        self.assertGreater(len(nl_files), 20)
        self.assertEqual(self.nl["fingerprints"]()["VitaPower NL 0.6.12 met opstartbeveiliging 1"],
                         nl_files)
        old_manifest = json.loads((ROOT / "tools/distributie-0.6.0.json").read_bytes())
        prefix = "driver/" + DOMAIN + "/"
        published = {name.removeprefix(prefix): digest for name, digest in old_manifest.items()
                     if name.startswith(prefix)}
        known = self.nl["fingerprints"]()
        self.assertGreater(len(published), 20)
        self.assertIn(published, known.values())
        # Reconstruct the immutable 0.6.0 catalogue from its original entries.
        # Ignore any future legacy update. It cannot become a migration source
        # solely by being added to the separate onsmam catalogue.
        previous = json.loads((NL / "vingerafdrukken.json").read_bytes())["known"]
        old_label = next(label for label, values in previous.items() if values == published)
        catalog = {"current_guarded": old_label, "guarded": published,
                   "known": {k: v for k, v in previous.items() if k != old_label and not k.startswith("VitaPower NL ")}}
        raw = (json.dumps(catalog, indent=2, ensure_ascii=False) + "\n").encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), old_manifest["driver/vingerafdrukken.json"])

    def test_wizard_requires_review_then_rollback_uses_the_right_catalogue(self):
        bundle, release = release_modules()
        before = self.old["apply"](self.config, "install")[0]
        original = self.old["contents"](self.target)
        self.assertEqual(bundle.check_guarded_driver(self.config), before)
        with self.assertRaises(ValueError):
            bundle.install_guarded_driver(self.config)
        with self.assertRaises(ValueError):
            bundle.install_guarded_driver(self.config, expected="afwezig", nl=True)
        self.assertEqual(self.old["contents"](self.target), original)
        now, token, _ = bundle.install_guarded_driver(self.config, expected=before)
        self.assertEqual(now, self.nl["GUARDED"])
        self.assertTrue(token)
        self.assertEqual(bundle.install_guarded_driver(self.config, expected=now, nl=True), (now, None, None))
        self.assertEqual(bundle.check_guarded_driver(self.config), now)
        result = release.apply_release(self.config, "guided", lambda: None)
        self.assertIsNone(result["driver_backup"])
        release.verify_release(self.config, "guided")
        state, _, _ = bundle.install_guarded_driver(self.config, expected=now, restore_token=token)
        self.assertEqual(state, before)
        self.assertEqual(self.old["contents"](self.target), original)
        with self.assertRaises(ValueError):
            release.verify_release(self.config, "guided")

    def test_full_update_migrates_a_managed_predecessor_and_keeps_the_new_line(self):
        bundle, release = release_modules()
        for manager in (self.old, self.nl):
            with self.subTest(label=manager["GUARDED"]):
                config = self.config.parent / manager["GUARDED"].split()[0]
                config.mkdir()
                (config / "configuration.yaml").write_bytes(b"default_config:\n")
                active = config / "custom_components" / DOMAIN
                label = manager["apply"](config, "install")[0]
                previous = manager["contents"](active)
                self.assertEqual(release.preview_release(config, "guided")[2], label)
                self.assertEqual(manager["contents"](active), previous)
                settings = config / "planner/config.json"
                settings.parent.mkdir()
                settings.write_bytes(b'{"key":"local-test"}')
                reviewed = release.prepare_release(config, "guided")
                self.assertIsNotNone(reviewed)
                self.assertEqual(manager["contents"](active), previous)
                transaction = release.apply_release(config, "guided", lambda: None, reviewed)
                self.assertTrue(transaction["changed"])
                if manager is self.old:
                    self.assertTrue(transaction["driver_backup"])
                    saved = config / ".vitapower-driver" / transaction["driver_backup"] / "vorige"
                    self.assertEqual(manager["contents"](saved), previous)
                else:
                    self.assertIsNone(transaction["driver_backup"])
                self.assertEqual(settings.read_bytes(), b'{"key":"local-test"}')
                self.assertEqual(bundle.check_guarded_driver(config), self.nl["GUARDED"])
                self.assertEqual(manager["contents"](active), self.nl["fingerprints"]()[self.nl["GUARDED"]])
                release.verify_release(config, "guided")
                self.assertFalse(release.apply_release(config, "guided", lambda: None)["changed"])
                local = active / "local.py"
                local.write_bytes(b"custom")
                with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
                    release.apply_release(config, "guided", lambda: None)
                self.assertEqual(local.read_bytes(), b"custom")

    def test_failed_configuration_validation_restores_public_driver_and_settings(self):
        bundle, release = release_modules()
        original = self.old["apply"](self.config, "install")[0]
        previous = self.old["contents"](self.target)
        settings = self.config / "configuration.yaml"
        before = settings.read_bytes()

        def fail():
            self.assertEqual(bundle.check_guarded_driver(self.config), self.nl["GUARDED"])
            raise ValueError("rejected test config")

        reviewed = release.prepare_release(self.config, "guided")
        self.assertIsNotNone(reviewed)
        with self.assertRaisesRegex(ValueError, "rejected test config"):
            release.apply_release(self.config, "guided", fail, reviewed)
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual(bundle.check_guarded_driver(self.config), original)
        self.assertEqual(self.old["contents"](self.target), previous)
        self.assertFalse((self.config / "packages/vitapower_control.yaml").exists())

    def test_monitor_unmanaged_and_unknown_drivers_do_not_migrate(self):
        bundle, release = release_modules()
        with patch.object(release, "check_guarded_driver", return_value="0.4.0 standaard"):
            with self.assertRaises(ValueError):
                release.apply_release(self.config, "guided", lambda: None)
        self.assertFalse(self.target.exists())
        self.target.mkdir(parents=True)
        local = self.target / "private.py"
        local.write_bytes(b"unrecognized")
        with self.assertRaises(ValueError):
            release.apply_release(self.config, "guided", lambda: None)
        release.apply_release(self.config, "monitor", lambda: None)
        release.verify_release(self.config, "monitor")
        self.assertEqual(local.read_bytes(), b"unrecognized")
        self.assertEqual(list(self.target.iterdir()), [local])
        self.assertFalse((self.config / ".vitapower-driver").exists())

    def test_switch_then_exact_rollback_and_no_automatic_downgrade(self):
        before = self.old["apply"](self.config, "install")[0]
        original = self.old["contents"](self.target)
        self.assertEqual(self.nl["apply"](self.config, "check")[0], before)
        self.assertEqual(self.old["contents"](self.target), original)
        after, token, _ = self.nl["apply"](self.config, "install", expected=before)
        self.assertTrue(token)
        self.assertEqual(after, self.nl["GUARDED"])
        self.assertEqual(self.nl["apply"](self.config, "install", expected=after), (after, None, None))
        with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
            self.old["apply"](self.config, "install")
        self.assertEqual(self.nl["apply"](self.config, "check")[0], after)
        self.assertEqual(self.nl["apply"](self.config, "restore", token, expected=after)[0], before)
        self.assertEqual(self.old["contents"](self.target), original)

    def test_local_changes_block_both_directions(self):
        before = self.old["apply"](self.config, "install")[0]
        file = self.target / "control.py"
        original = file.read_bytes()
        file.write_bytes(b"local")
        with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
            self.nl["apply"](self.config, "install", expected=before)
        self.assertEqual(file.read_bytes(), b"local")
        file.write_bytes(original)
        after, token, _ = self.nl["apply"](self.config, "install", expected=before)
        extra = self.target / "personal.py"
        extra.write_bytes(b"custom")
        with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
            self.nl["apply"](self.config, "restore", token, expected=after)
        self.assertEqual(extra.read_bytes(), b"custom")

    def test_incomplete_or_modified_staging_never_reaches_config(self):
        project = self.config.parent / "project"
        copy = project / NL.name
        shutil.copytree(NL, copy)
        original = self.old["apply"](self.config, "install")[0]
        probe = copy / DOMAIN / "limits.py"
        probe.write_bytes(b"# local\n")
        with self.assertRaises(ValueError):
            driver_files(project, DRIVER_NL)
        with self.assertRaisesRegex(ValueError, "onvolledig of gewijzigd"):
            runpy.run_path(str(copy / "beheer.py"))["apply"](self.config, "install")
        self.assertEqual(self.old["apply"](self.config, "check")[0], original)

    def test_interruption_needs_the_reviewed_transaction_to_finish(self):
        before = self.old["apply"](self.config, "install")[0]
        original = Path.rename

        def interrupt(path, dest):
            if path.name == "gereed":
                raise KeyboardInterrupt
            return original(path, dest)

        with patch.object(Path, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
            self.nl["apply"](self.config, "install", expected=before)
        self.assertFalse(self.target.exists())
        pending = self.nl["apply"](self.config, "check", preview_recovery=True)[0]
        self.assertIn("Onderbroken bewerking", pending)
        bundle, release = release_modules()
        self.assertEqual(bundle.check_guarded_driver(self.config), pending)
        with self.assertRaisesRegex(ValueError, "onderbroken driverbewerking"):
            release.apply_release(self.config, "guided", lambda: None)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.config / "packages").exists())
        self.assertEqual(bundle.check_guarded_driver(self.config), pending)
        with self.assertRaisesRegex(ValueError, "sinds de controle"):
            self.nl["apply"](self.config, "install", expected=before)
        now, token, recovered = bundle.install_guarded_driver(self.config, expected=pending)
        self.assertEqual(now, self.nl["GUARDED"])
        self.assertEqual(token, recovered)
        self.assertEqual(self.nl["apply"](self.config, "restore", token, expected=now)[0], before)
        self.assertEqual(self.old["apply"](self.config, "check")[0], before)
