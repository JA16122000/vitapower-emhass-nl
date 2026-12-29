"""The HACS asset is a single integration. The optional manual files are separate."""
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from maak_marktplaatspakket import COMPONENT, INDEX, component_files
from maak_release_zip import build
from installeren import files, install


class PackageBoundaries(unittest.TestCase):
    def test_complete_reviewed_package(self):
        with ZipFile(BytesIO(build())) as data:
            names = data.namelist()
            self.assertEqual(names, json.loads((ROOT / INDEX).read_bytes()))
            self.assertEqual([n for n in names if n.endswith("manifest.json")], ["manifest.json"])
            self.assertEqual(json.loads(data.read("manifest.json"))["domain"], "vitapower_setup")
            self.assertFalse(any(n.endswith(".zip") or n.startswith(("custom_components/", "packages/",
                              "planner/", "driver_nl/", "alphaess_modbus_vitapower/")) for n in names))
            for name in ("driver/control.py", "driver/limits.py", "driver/guard.py",
                         "driver/vendor/protocol/device.py", "www/vitapower-plan-card.js",
                         "www/vitapower-hulp/index.html", "driver/LICENTIE-UPSTREAM.txt"):
                self.assertTrue(data.read(name))
            self.assertEqual(set(names), {p.relative_to(ROOT / COMPONENT).as_posix()
                for p in (ROOT / COMPONENT).rglob("*") if p.is_file() and "__pycache__" not in p.parts})

    def test_manual_install_preserves_configuration_and_legacy_driver(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            keep = ["configuration.yaml", "www/vitapower-plan-card.js",
                    "custom_components/alphaess_modbus_vitapower/__init__.py",
                    "custom_components/vitapower_setup/__init__.py", "planner/config.json"]
            for name in keep:
                (dest/name).parent.mkdir(exist_ok=True,parents=True)
                (dest/name).write_bytes(b"local installation")
            install(dest, files(ROOT), update=True)
            for name in keep:
                self.assertEqual((dest/name).read_bytes(), b"local installation")

    def test_extra_files_are_excluded_and_stale_assets_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in ("dashboard", "handleiding", str(COMPONENT)):
                shutil.copytree(ROOT / sub, root / sub)
            (root/"tools").mkdir()
            for file in (INDEX, "hacs.json"):
                shutil.copyfile(ROOT / file, root / file)
            extra = root / COMPONENT / "debug_local.py"
            extra.write_bytes(b"local")
            self.assertNotIn("debug_local.py", ZipFile(BytesIO(build(root))).namelist())
            entry = root / INDEX
            index = json.loads(entry.read_bytes())
            for unsafe in ("../test.py", "/test.py", "driver/manifest.json", "bundle.zip", "secrets.yaml"):
                entry.write_text(json.dumps(sorted(index+[unsafe])))
                with self.assertRaises((OSError,ValueError)):
                    component_files(root)
            entry.write_text(json.dumps(index))
            (root / COMPONENT / "www/vitapower-plan-card.js").write_bytes(b"stale")
            with self.assertRaises(ValueError):
                build(root)
