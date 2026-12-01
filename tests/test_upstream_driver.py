"""Exercise the release merge without contacting GitHub or any device."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from tools import sync_driver_upstream as updater


OLD = "a" * 40
NEW = "b" * 40


def manifest(version):
    return json.dumps({"domain": updater.DOMAIN, "version": version}).encode()


class DriverUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old = self.root / "old"
        self.new = self.root / "new"
        self.project = self.root / "project"
        component = Path("custom_components", updater.DOMAIN)
        previous = self.old / component
        previous.mkdir(parents=True)
        (self.old / "library").mkdir()
        for path in (self.old / "LICENSE", self.old / "library" / "LICENSE"):
            path.write_bytes(b"Original upstream license\n")
        library = previous / "vendor" / updater.DOMAIN
        library.mkdir(parents=True)
        (library / "__init__.py").write_bytes(b"")
        (previous / "manifest.json").write_bytes(manifest("0.4.0"))
        for name in updater.GUARD_FILES:
            (previous / name).write_bytes(b"# source\na\nb\nc\nd\ne\nf\ng\nh\nlast\n")
        (previous / "removed.json").write_bytes(b"{}")
        shutil.copytree(self.old, self.new)
        self.incoming = self.new / component
        (self.incoming / "manifest.json").write_bytes(manifest("0.4.1"))
        self.local = self.project / "driver" / updater.DOMAIN
        shutil.copytree(previous, self.local)
        for name in updater.GUARD_FILES:
            path = self.local / name
            path.write_bytes(updater.GUARD_NOTICE + b" local guard\n" + path.read_bytes())
        shutil.copyfile(self.old / "LICENSE", self.local / updater.LICENSE)
        (self.local / updater.CHANGES).write_text(
            "AlphaESS VitaPower (Modbus) 0.4.0 met lokale opstartbeveiliging 1\n"
            f"Vaste versie: {updater.UPSTREAM}/tree/{OLD}\n"
            "Lokale wijzigingen ten opzichte van de oorspronkelijke 0.4.0:\n",
            encoding="utf-8",
        )

    def update(self):
        updater.sync(self.project, self.old, self.new, OLD, NEW, "0.4.1")

    def test_updates_source_and_provenance_while_retaining_guard(self):
        control = self.incoming / "control.py"
        control.write_bytes(control.read_bytes().replace(b"last", b"upstream function"))
        (self.incoming / "removed.json").unlink()
        (self.incoming / "extra.png").write_bytes(b"\x00\x01")
        (self.new / "library" / "NOTICE").write_bytes(b"Library attribution")
        self.update()
        self.assertEqual((self.local / "manifest.json").read_bytes(), manifest("0.4.1"))
        self.assertIn(b"local guard", (self.local / "control.py").read_bytes())
        self.assertIn(b"upstream function", (self.local / "control.py").read_bytes())
        self.assertFalse((self.local / "removed.json").exists())
        self.assertEqual((self.local / "extra.png").read_bytes(), b"\x00\x01")
        self.assertEqual((self.local / "NOTICE-MODBUS-NOTICE").read_bytes(), b"Library attribution")
        self.assertIn(NEW, (self.local / updater.CHANGES).read_text(encoding="utf-8"))
        self.assertNotIn("0.4.0", (self.local / updater.CHANGES).read_text(encoding="utf-8"))

    def test_already_synchronized_tree_is_unchanged(self):
        before = updater.tree(self.local)
        updater.sync(self.project, self.old, self.old, OLD, OLD, "0.4.0")
        self.assertEqual(updater.tree(self.local), before)

    def test_conflict_leaves_whole_original_tree_unchanged(self):
        target = self.local / "control.py"
        target.write_bytes(target.read_bytes().replace(b"last", b"local"))
        incoming = self.incoming / "control.py"
        incoming.write_bytes(incoming.read_bytes().replace(b"last", b"new"))
        (self.incoming / "a-new-file").write_bytes(b"new")
        before = updater.tree(self.local)
        with self.assertRaisesRegex(ValueError, "samenvoeging nodig voor control.py"):
            self.update()
        self.assertEqual(updater.tree(self.local), before)

    def test_new_license_and_removed_guard_need_review(self):
        before = updater.tree(self.local)
        for license_file in (self.new / "LICENSE", self.new / "library" / "LICENSE"):
            license_file.write_bytes(b"New license")
        with self.assertRaisesRegex(ValueError, "driverlicentie"):
            self.update()
        for license_file in (self.new / "LICENSE", self.new / "library" / "LICENSE"):
            shutil.copyfile(self.old / "LICENSE", license_file)
        (self.incoming / "number.py").unlink()
        with self.assertRaisesRegex(ValueError, "samenvoeging nodig voor number.py"):
            self.update()
        self.assertEqual(updater.tree(self.local), before)


if __name__ == "__main__":
    unittest.main()
