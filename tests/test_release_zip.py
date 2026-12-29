"""Controleer de precieze indeling die de Marktplaats in de integratiemap uitpakt."""
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import maak_release_zip as release


class ReleaseZip(unittest.TestCase):
    def test_reproducible_and_matches_manual_install(self):
        package = release.build()
        self.assertEqual(package, release.build())
        self.assertEqual(release.ASSET, "vitapower_setup.zip")
        with ZipFile(BytesIO(package)) as archive, ZipFile(ROOT / "Home-Assistant-installatie.zip") as manual:
            self.assertIsNone(archive.testzip())
            prefix = "custom_components/vitapower_setup/"
            expected = {t.relative_to(release.COMPONENT).as_posix() for _, t in release.component_files(ROOT)}
            self.assertCountEqual(archive.namelist(), expected)
            self.assertFalse(any(n.startswith(("custom_components/", "www/", "driver/")) for n in manual.namelist()))
            self.assertIn("driver/guard.py", expected)
            self.assertIn("www/vitapower-plan-card.js", expected)
            self.assertNotIn("bundle.zip", expected)
            self.assertEqual(json.loads(archive.read("manifest.json")), json.loads(manual.read("vitapower-pakket.json")))
            for name in expected:
                self.assertEqual((ROOT / prefix / name).read_bytes(), archive.read(name), name)

    def test_rejects_duplicate_member(self):
        copies = release.component_files(ROOT)
        with patch.object(release, "component_files", return_value=copies + copies[:1]), self.assertRaises(ValueError):
            release.build()

    def test_no_local_files_and_no_path_escape(self):
        with ZipFile(BytesIO(release.build())) as archive:
            for name in archive.namelist():
                self.assertFalse(name.startswith(("/", "custom_components/", ".")))
                self.assertNotIn("..", Path(name).parts)
                self.assertNotIn("__pycache__", name)
                self.assertNotIn("secrets.yaml", name)
