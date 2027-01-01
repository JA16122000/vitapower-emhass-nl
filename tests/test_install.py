import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from installeren import PRIOR_HASHES, ROOT, digest, files, install, prior_hashes, driver_files, main as install_cli
from maak_installatiemap import build
from maak_uitgave import INSTALL_NAME, PREFIX, SOURCE_NAME, distribution, source_files


class Install(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.tmp = Path(self.work.name)
        self.dst = self.tmp / "home"
        self.src = self.tmp / "sample"
        self.src.write_text("distributie")
        self.capture = io.StringIO()
        output = contextlib.redirect_stdout(self.capture)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def test_distribution(self):
        paths = [d.as_posix() for _, d in files(ROOT, tibber=True)]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertTrue(all(s.is_file() for s, _ in files(ROOT, tibber=True)))
        self.assertIn("packages/vitapower_tibber.yaml", paths)
        self.assertFalse(any(x.startswith(("www/", "driver/", "custom_components/")) for x in paths))
        self.assertIn("vitapower-pakket.json", paths)
        self.assertIn("LEES-MIJ-EERST-VITAPOWER.txt", paths)
        self.assertIn("planner/config.example.json", paths)
        self.assertNotIn("planner/config.json", paths)
        self.assertNotIn("configuration.yaml", paths)
        both = {d.as_posix() for _, d in files(ROOT, tibber=True, nordpool=True)}
        self.assertIn("vitapower/leveranciers.yaml", both)
        self.assertIn("vitapower/prijsbronnen.yaml", both)
        self.assertIn("vitapower/marktcontract.yaml", both)
        self.assertIn("packages/vitapower_nordpool.yaml", both)
        self.assertNotIn("packages/vitapower_nordpool.yaml", paths)

    def test_cli_update_follows_installed_optional_adapters_and_preserves_user_changes(self):
        packages = self.dst / "packages"
        packages.mkdir(parents=True)
        for current, other in (("tibber", "nordpool"), ("nordpool", "tibber")):
            name = f"vitapower_{current}.yaml"
            path = packages / name
            path.write_text("original from previous version")
            known = {f"packages/{name}": {digest(path)}}
            with patch("installeren.prior_hashes", return_value=known), \
                    patch.object(sys, "argv", ["installeren.py", str(self.dst), "--bijwerken"]):
                install_cli()
                self.assertEqual(path.read_bytes(), (ROOT / "optional" / name).read_bytes())
                self.assertFalse((packages / f"vitapower_{other}.yaml").exists())
                path.write_text("own settings")
                install_cli()
                self.assertEqual(path.read_text(), "own settings")
                path.unlink()

    def test_dry_run_and_existing_config(self):
        copies = [(self.src, Path("a")), (self.src, Path("b"))]
        install(self.dst, copies, preview=True)
        self.assertFalse(self.dst.exists())
        self.dst.mkdir()
        (self.dst / "b").write_text("custom")
        with self.assertRaises(ValueError):
            install(self.dst, copies)
        self.assertFalse((self.dst / "a").exists())
        self.assertEqual((self.dst / "b").read_text(), "custom")

    def test_repeat_and_upgrade_preserve_own_files(self):
        self.dst.mkdir()
        (self.dst / "settings.py").write_text("oude distributie")
        old = {"settings.py": {digest(self.dst / "settings.py")}}
        (self.dst / "vitapower").mkdir()
        (self.dst / "vitapower/meters.yaml").write_text("eigen meters")
        copies = [(self.src, Path("settings.py")), (self.src, Path("vitapower/meters.yaml"))]
        install(self.dst, copies, preview=True, update=True, old=old)
        self.assertEqual((self.dst / "settings.py").read_text(), "oude distributie")
        install(self.dst, copies, update=True, old=old)
        install(self.dst, copies, update=True, old=old)
        self.assertEqual((self.dst / "settings.py").read_text(), "distributie")
        self.assertEqual((self.dst / "vitapower/meters.yaml").read_text(), "eigen meters")

    def test_refuse_unknown_modified_package_and_symbolic_links(self):
        self.dst.mkdir()
        (self.dst / "package.yaml").write_text("persoonlijke-regels")
        copies = [(self.src, Path("new")), (self.src, Path("package.yaml"))]
        with self.assertRaises(ValueError):
            install(self.dst, copies, update=True, old={"package.yaml": {"different"}})
        self.assertFalse((self.dst / "new").exists())
        (self.dst / "shortcut").symlink_to(self.src)
        with self.assertRaises(ValueError):
            install(self.dst, [(self.src, Path("shortcut"))])

    def test_ordinary_idempotent_install_and_prior_manifest(self):
        copies = [(self.src, Path("new"))]
        install(self.dst, copies)
        install(self.dst, copies)
        self.assertEqual((self.dst / "new").read_text(), "distributie")
        hashes = prior_hashes()
        for name in PRIOR_HASHES:
            original = json.loads((ROOT / "tools" / name).read_text())
            self.assertIn("planner/emhass_plan.py", original)
            version = re.match(r"distributie-(\d+)\.(\d+)\.(\d+)", name)
            self.assertIsNotNone(version, name)
            if tuple(map(int, version.groups())) >= (0, 6, 24):
                self.assertIn("vitapower-pakket.json", original)
                self.assertFalse(any(p.startswith(("www/", "driver/", "driver_nl/", "custom_components/"))
                                     for p in original), name)
            else:
                self.assertIn("www/vitapower-plan-card.js", original)
            self.assertNotIn("planner/config.json", original)
            self.assertTrue(all(len(d) == 64 and d in hashes[path] for path, d in original.items()))

    def test_manual_upgrade_accepts_pre_calendar_manifest_and_calendar_successors(self):
        # The last release before separate stable and beta settings.
        rel = Path("custom_components/vitapower_setup/manifest.json")
        target = self.dst / rel
        target.parent.mkdir(parents=True)
        template = b"""{
  "domain": "vitapower_setup",
  "name": "VitaPower installatiehulp",
  "after_dependencies": ["hassio", "marketplace"],
  "categories": [
    "energy.solar_batteries",
    "energy.energy_prices"
  ],
  "codeowners": [
    "@JA16122000"
  ],
  "config_flow": true,
  "documentation": "https://github.com/JA16122000/vitapower-emhass-nl#readme",
  "integration_type": "service",
  "iot_class": "local_polling",
  "issue_tracker": "https://github.com/JA16122000/vitapower-emhass-nl/issues",
  "version": "%s"
}
"""

        def manifest(version):
            return template % version.encode()

        target.write_bytes(manifest("0.6.14"))
        hashes = prior_hashes()
        self.assertIn(digest(target), hashes[rel.as_posix()])
        predecessors = ("0.6.15", "0.6.16", "0.6.17", "0.6.18", "0.6.19b1", "0.6.19b2",
                        "0.6.19b3", "0.6.19b4", "0.6.19", "0.6.20", "0.6.21")
        for version in (*predecessors, "0.6.23", "2027.1.0b1", "2027.1.0", "2027.12.4", "2028.1.0"):
            self.src.write_bytes(manifest(version))
            install(self.dst, [(self.src, rel)], update=True, old=hashes)
            self.assertEqual(target.read_bytes(), manifest(version))
            if version in predecessors:
                # This real predecessor must already be in the shipped catalogue.
                self.assertIn(digest(target), hashes[rel.as_posix()])
            else:
                # Simulate the next release adding its predecessor.
                hashes[rel.as_posix()].add(digest(target))
        target.write_bytes(b"local edit")
        with self.assertRaises(ValueError):
            install(self.dst, [(self.src, rel)], update=True, old=hashes)
        self.assertEqual(target.read_bytes(), b"local edit")

    def test_upgrade_original_02_manifest_preserves_customization_and_repeats(self):
        # Original 0.2 manifest, including whitespace. Its hash is part of the published old release.
        new_manifest = Path("custom_components/vitapower_setup/manifest.json")
        data = json.loads((ROOT / new_manifest).read_text())
        v02 = {
            "domain": "vitapower_setup", "name": "VitaPower installatiehulp", "codeowners": [],
            "config_flow": True, "documentation": "https://www.home-assistant.io/docs/configuration/packages/",
            "integration_type": "service", "iot_class": "local_polling", "version": "0.2.0b1"
        }
        manifest = self.dst / new_manifest
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes((json.dumps(v02, ensure_ascii=False, indent=2) + "\n").encode())
        saved = {}
        for path in ("configuration.yaml", "secrets.yaml", "planner/config.json", "vitapower/hardware.yaml",
                     "vitapower-dashboard.yaml", "packages/vitapower_tibber.yaml", "packages/vitapower_nordpool.yaml",
                     "custom_components/mijn_integratie/__init__.py"):
            target = self.dst / path
            target.parent.mkdir(parents=True, exist_ok=True)
            saved[target] = ("eigen inhoud " + path).encode()
            target.write_bytes(saved[target])
        copies = files(ROOT, tibber=True, nordpool=True)
        install(self.dst, copies, update=True, preview=True)
        self.assertEqual(json.loads(manifest.read_text())["version"], "0.2.0b1")
        install(self.dst, copies, update=True)
        install(self.dst, copies, update=True)
        self.assertEqual(json.loads(manifest.read_text())["version"], "0.2.0b1")
        self.assertEqual(json.loads((self.dst / "vitapower-pakket.json").read_bytes()), data)
        for path, contents in saved.items():
            self.assertEqual(path.read_bytes(), contents, str(path))

    def test_source_tree_export_excludes_local_secrets_and_scratch_code(self):
        root = self.tmp / "source"
        shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns("__pycache__", ".git"))
        private = ("planner/config.json", "planner/local_secret.py", "vitapower/secrets.yaml",
                   "packages/privately_added.yaml", "driver/alphaess_modbus_vitapower/geheim.json",
                   "tests/test_local_token.py", "docs/afbeeldingen/private.png", "docs/releases/local.md")
        for name in private:
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("private")
        published = {src.relative_to(root).as_posix() for src, _ in files(root)}
        published.update(src.relative_to(root).as_posix() for src in source_files(root))
        self.assertFalse(set(private) & published)
        (root / "driver/alphaess_modbus_vitapower/number.py").write_text("incomplete transfer")
        with self.assertRaises(ValueError):
            driver_files(root)

    def test_build_installer_is_self_contained(self):
        build(self.dst)
        self.assertFalse((self.dst / "custom_components").exists())
        self.assertFalse((self.dst / "www").exists())
        self.assertTrue((self.dst / "packages/vitapower_tibber.yaml").is_file())
        self.assertTrue((self.dst / "packages/vitapower_nordpool.yaml").is_file())
        for name in ("resume_shadow.py", "queue_shadow.py", "plan_shadow.py"):
            self.assertEqual((self.dst / "planner" / name).read_bytes(), (ROOT / "planner" / name).read_bytes())
        self.assertFalse((self.dst / "driver").exists())
        self.assertFalse((self.dst / "custom_components/alphaess_modbus_vitapower").exists())
        self.assertFalse((self.dst / "configuration.yaml").exists())
        self.assertFalse((self.dst / "planner/config.json").exists())
        self.assertFalse((self.dst / "tools").exists())
        self.assertFalse(any(self.dst.rglob("__pycache__")))
        with self.assertRaises(ValueError):
            build(self.dst)

    def test_source_zip_contains_exact_installer_and_qa_files(self):
        output = self.tmp / "uitgave"
        distribution(output)
        source = output / SOURCE_NAME
        # The README also links the installer committed at the repository root.
        # Compare payloads, so zlib/Python compression differences do not matter.
        with ZipFile(ROOT / INSTALL_NAME) as published, ZipFile(output / INSTALL_NAME) as built:
            self.assertEqual(set(published.namelist()), set(built.namelist()))
            for name in built.namelist():
                self.assertEqual(published.read(name), built.read(name), name)
        with ZipFile(source) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read(PREFIX + INSTALL_NAME), (output / INSTALL_NAME).read_bytes())
            for name in ("docs/afbeeldingen/0.6.26/nom.gif", "docs/dashboard-in-beeld.md",
                         "docs/sensoren-in-beeld.md", "docs/releases/0.6.27.md",
                         "docs/tibber-pulse.md", "docs/meetonderbrekingen.md", "docs/energiezuinige-modus.md"):
                self.assertEqual(archive.read(PREFIX + name), (ROOT / name).read_bytes(), name)
            for name in (".gitattributes", ".github/workflows/controle.yml", "docs/driver.md", "tests/core_smoke.py",
                         "tools/distributie-0.6.18.json", "tools/distributie-0.6.19b3.json",
                         "tools/distributie-0.6.19b4.json", "tools/distributie-0.6.19.json",
                         "tools/distributie-0.6.20.json", "tools/distributie-0.6.21.json",
                         "planner/resume_shadow.py", "planner/queue_shadow.py", "planner/plan_shadow.py",
                         "tests/test_resume_shadow.py", "tests/test_queue_shadow.py", "tests/test_plan_shadow.py",
                         "tests/test_b4_bediening.py", "tests/test_register_entities.py",
                         "tests/test_register_reads.py", "tests/test_practice.py",
                         "tools/cycle_evidence.py", "tests/test_cycle_evidence.py",
                         "tools/distributie-0.2.0-beta.json", "driver/alphaess_modbus_vitapower/LICENTIE-UPSTREAM.txt"):
                self.assertIn(PREFIX + name, archive.namelist())
        with self.assertRaises(ValueError):
            distribution(output)
