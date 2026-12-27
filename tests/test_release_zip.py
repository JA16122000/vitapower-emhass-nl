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
            expected = {n.removeprefix(prefix) for n in manual.namelist() if n.startswith(prefix)}
            self.assertCountEqual(archive.namelist(), expected)
            self.assertTrue({"manifest.json", "__init__.py", "bundle.zip", "translations/nl.json"} <= expected)
            with tempfile.TemporaryDirectory() as tmp:
                destination = Path(tmp) / release.COMPONENT
                archive.extractall(destination)
                for name in expected:
                    self.assertEqual((destination / name).read_bytes(), manual.read(prefix + name), name)
            self.assertEqual(json.loads(archive.read("manifest.json")),
                             json.loads((ROOT / prefix / "manifest.json").read_bytes()))

    def test_rejects_stale_bundle_and_duplicate(self):
        with patch.object(release, "bundle", return_value=b"stale"), self.assertRaises(ValueError):
            release.build()
        copies = release.files(ROOT)
        duplicate = next(item for item in copies if item[1].is_relative_to(release.COMPONENT))
        with patch.object(release, "files", return_value=copies + [duplicate]), self.assertRaises(ValueError):
            release.build()

    def test_no_local_files_and_no_path_escape(self):
        with ZipFile(BytesIO(release.build())) as archive:
            for name in archive.namelist():
                self.assertFalse(name.startswith(("/", "custom_components/", ".")))
                self.assertNotIn("..", Path(name).parts)
                self.assertNotIn("__pycache__", name)
                self.assertNotIn("secrets.yaml", name)
