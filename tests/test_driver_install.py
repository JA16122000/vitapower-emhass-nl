"""Offline installation, compatibility and interrupted-swap checks."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


DRIVER = Path(__file__).resolve().parents[1] / "driver"
spec = importlib.util.spec_from_file_location("vp_driver_beheer", DRIVER / "beheer.py")
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


class InstallationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name)
        (self.config / "configuration.yaml").write_text("default_config:\n")
        self.target = self.config / "custom_components" / manager.DOMAIN

    def manage(self, action, backup=None):
        return manager.apply(self.config, action, backup)

    def test_fresh_install_check_reinstall_restore(self):
        self.assertEqual(self.manage("check")[0], manager.ABSENT)
        self.assertFalse((self.config / ".vitapower-driver").exists())
        state, previous, _ = self.manage("install")
        self.assertEqual(state, manager.GUARDED)
        self.assertIsNotNone(previous)
        self.assertEqual(self.manage("install"), (state, None, None))
        self.assertEqual(self.manage("check")[0], state)
        self.assertEqual(self.manage("restore", previous)[0], manager.ABSENT)
        self.assertFalse(self.target.exists())

    def test_bytes_of_unknown_installation_stay_intact(self):
        self.target.mkdir(parents=True)
        file = self.target / "control.py"
        file.write_bytes(b"local")
        with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
            self.manage("install")
        self.assertEqual(file.read_bytes(), b"local")

    def test_modified_guarded_install_is_preserved_on_rollback(self):
        _, backup, _ = self.manage("install")
        extra = self.target / "mijn_uitbreiding.py"
        extra.write_bytes(b"local")
        with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
            self.manage("restore", backup)
        self.assertTrue(extra.exists())

    def test_refuse_symlinked_target_and_invalid_backup(self):
        self.target.parent.mkdir()
        other = self.config / "other"
        other.mkdir()
        try:
            self.target.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("directory symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "Symbolische"):
            self.manage("install")
        self.target.unlink()
        with self.assertRaisesRegex(ValueError, "herstelnummer"):
            self.manage("restore", "../other")

    def test_stock_upgrade_restore_with_interrupted_swap(self):
        # Model a known predecessor without redistributing the unguarded writer.
        self.target.mkdir(parents=True)
        control = self.target / "control.py"
        control.write_bytes(b"known test fixture")
        known = manager.fingerprints()
        known["0.4.0 standaard"] = manager.contents(self.target)
        old_rename = Path.rename

        def interrupted(path, destination):
            if path.name == "gereed":
                raise KeyboardInterrupt
            return old_rename(path, destination)

        with patch.object(manager, "fingerprints", return_value=known):
            with patch.object(Path, "rename", interrupted), self.assertRaises(KeyboardInterrupt):
                self.manage("install")
            self.assertFalse(self.target.exists())
            with self.assertRaisesRegex(ValueError, "onderbroken"):
                self.manage("check")
            state, unused, recovered = self.manage("install")
            self.assertEqual((state, unused), (manager.GUARDED, None))
            self.assertIsNotNone(recovered)
            self.assertEqual(self.manage("restore", recovered)[0], "0.4.0 standaard")
            self.assertEqual(control.read_bytes(), b"known test fixture")

    def test_bytecode_cache_does_not_prevent_reinstallation(self):
        self.manage("install")
        cache = self.target / "__pycache__"
        cache.mkdir()
        (cache / "control.cpython-313.pyc").write_bytes(b"cache")
        self.assertEqual(self.manage("install")[1], None)
        (cache / "local.py").write_text("custom")
        with self.assertRaisesRegex(ValueError, "gewijzigde driver"):
            self.manage("install")
