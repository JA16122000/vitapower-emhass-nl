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
from maak_release_zip import build

DOMAIN = DRIVER_NL.name
LEGACY = ROOT / "driver"
NL = ROOT / "driver_nl"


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
        for _, target in files(ROOT):
            self.assertNotIn(target.parts[0], ("driver", "driver_nl", "custom_components"))
        with ZipFile(BytesIO(build())) as archive:
            self.assertIn("driver/control.py", archive.namelist())
            self.assertNotIn("driver/manifest.json", archive.namelist())
            self.assertEqual(archive.read("driver/LICENTIE-UPSTREAM.txt"),
                             (NL / DOMAIN / "LICENTIE-UPSTREAM.txt").read_bytes())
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
        self.assertEqual(self.nl["GUARDED"], "VitaPower NL 0.6.22 met opstartbeveiliging 1")
        for package in ("0.6.19", "0.6.20", "0.6.21"):
            with self.subTest(package=package):
                sent = json.loads((ROOT / f"tools/distributie-{package}.json").read_bytes())
                driver = {name.removeprefix(prefix): digest for name, digest in sent.items()
                          if name.startswith(prefix)}
                self.assertGreater(len(driver), 20)
                self.assertEqual(driver, catalogue["VitaPower NL 0.6.19 met opstartbeveiliging 1"])
                self.assertNotEqual(driver, catalogue[self.nl["GUARDED"]])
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
