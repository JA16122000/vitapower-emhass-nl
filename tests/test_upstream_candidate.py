"""Controleer de overdracht van een update tussen de twee Actions-jobs met echte lokale Git-objecten."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[1] / "tools/upstream_candidate.py"
spec = importlib.util.spec_from_file_location("upstream_candidate", TOOL)
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)


class UpstreamCandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "pakket"
        self.artifact = self.root / "artifact"
        self.repo.mkdir()
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.repo)
        candidate.git("init", "--initial-branch=main")
        candidate.git("config", "core.autocrlf", "false")
        candidate.git("config", "user.name", "Test")
        candidate.git("config", "user.email", "test@example.invalid")
        self.write(candidate.LOCK, b'{"driver":{"tag":"0.4.0"},"emhass":{"tag":"v1.2.3"}}\n')
        self.write(candidate.MANIFEST, b'{"version":"0.6.24"}\n')
        self.old_flow = b'    "files_url": REPOSITORY+"/releases/download/v0.6.24/Home-Assistant-installatie.zip",\n'
        self.new_flow = self.old_flow.replace(b"v0.6.24/", b"v0.6.25b1/")
        self.write(candidate.FLOW, self.old_flow)
        self.write(candidate.GUIDE, b"EMHASS 1.2.3\n")
        self.write(candidate.PACKAGED_GUIDE, b"EMHASS 1.2.3\n")
        candidate.git("add", ".")
        candidate.git("commit", "-m", "Basis")
        self.base = candidate.git("rev-parse", "HEAD").decode().strip()
        self.write(candidate.LOCK, b'{"driver":{"tag":"0.4.0"},"emhass":{"tag":"v1.2.4"}}\n')
        self.write(candidate.MANIFEST, b'{"version":"0.6.25b1"}\n')
        self.write(candidate.FLOW, self.new_flow)
        self.notes = "docs/releases/0.6.25b1.md"
        self.write(self.notes, b"EMHASS bijgewerkt.\n")
        self.write("Home-Assistant-installatie.zip", b"binair\x00bestand")
        self.remote = {"refs/heads/main": self.base}

    def write(self, path, content):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def publish_from_clean_base(self):
        candidate.git("reset", "--hard", self.base)

        def create_only(ref, commit):
            self.assertNotIn(ref, self.remote)
            self.remote[ref] = commit
            return subprocess.CompletedProcess([], 0)

        with patch.object(candidate, "remote_ref", side_effect=self.remote.get), \
             patch.object(candidate, "fetch_branch", side_effect=self.remote.__getitem__), \
             patch.object(candidate, "create_branch", side_effect=create_only):
            candidate.publish(self.artifact)

    def test_binary_new_files_and_retry_after_release_note_amendment(self):
        for path in (candidate.GUIDE, candidate.PACKAGED_GUIDE):
            self.write(path, b"EMHASS 1.2.4\n")
        candidate.prepare(self.artifact)
        self.publish_from_clean_base()
        self.assertEqual(self.remote["refs/heads/main"], self.base)
        branches = [b for b in self.remote if b != "refs/heads/main"]
        self.assertEqual(len(branches), 1)
        branch = branches[0]
        self.assertRegex(branch, r"^refs/heads/onderhoud/upstream-[0-9a-f]{64}$")
        commit = self.remote[branch]
        self.assertEqual(candidate.git("show", commit + ":" + candidate.FLOW), self.new_flow)
        self.assertEqual(candidate.git("show", commit + ":" + candidate.PACKAGED_GUIDE), b"EMHASS 1.2.4\n")
        self.assertEqual(candidate.git("show", commit + ":Home-Assistant-installatie.zip"), b"binair\x00bestand")
        self.publish_from_clean_base()
        self.assertEqual(self.remote[branch], commit)

        candidate.git("reset", "--hard", self.base)
        candidate.git("checkout", "--detach", commit)
        self.write(self.notes, b"Volledige Nederlandstalige uitleg.\n")
        candidate.git("add", self.notes)
        candidate.git("commit", "-m", "Verduidelijk de wijziging")
        reviewed = candidate.git("rev-parse", "HEAD").decode().strip()
        self.remote[branch] = reviewed
        self.publish_from_clean_base()
        self.assertEqual(self.remote[branch], reviewed)

        candidate.git("reset", "--hard", self.base)
        candidate.git("checkout", "--detach", reviewed)
        self.write("README.md", b"andere wijziging")
        candidate.git("add", "README.md")
        candidate.git("commit", "-m", "Extra bestand")
        self.remote[branch] = candidate.git("rev-parse", "HEAD").decode().strip()
        with self.assertRaisesRegex(ValueError, "andere wijzigingen"):
            self.publish_from_clean_base()

    def test_unchanged_guide_is_accepted(self):
        candidate.prepare(self.artifact)
        self.publish_from_clean_base()
        self.assertEqual(len(self.remote), 2)

    def test_rejects_stale_link_other_url_extra_code_and_manifest_changes(self):
        for content in (self.old_flow, self.new_flow.replace(b"v0.6.25b1", b"v0.6.26"),
                        self.new_flow.replace(b"REPOSITORY", b"OTHER"), self.new_flow + b"extra = True\n"):
            with self.subTest(content=content), self.assertRaisesRegex(ValueError, "config_flow"):
                self.write(candidate.FLOW, content)
                candidate.prepare(self.artifact)
        self.write(candidate.FLOW, self.new_flow)
        self.write(candidate.MANIFEST, b'{"version":"0.6.25b1","dependencies":["other"]}\n')
        with self.assertRaisesRegex(ValueError, "manifest"):
            candidate.prepare(self.artifact)
        self.assertFalse(self.artifact.exists())

    def test_rejects_one_sided_or_different_guide_updates(self):
        for source, copy in ((b"new", b"EMHASS 1.2.3\n"), (b"EMHASS 1.2.3\n", b"new"), (b"new", b"new\n")):
            with self.subTest(source=source, copy=copy), self.assertRaisesRegex(ValueError, "handleiding"):
                self.write(candidate.GUIDE, source)
                self.write(candidate.PACKAGED_GUIDE, copy)
                candidate.prepare(self.artifact)
        self.assertFalse(self.artifact.exists())

    def test_rejects_executable_bit_on_checked_files(self):
        candidate.git("add", "--all")
        candidate.git("update-index", "--chmod=+x", candidate.FLOW)
        with self.assertRaisesRegex(ValueError, "rechten"):
            candidate.validate_index()

    def test_publish_rechecks_flow_and_guide_without_checking_out_patch(self):
        for path, content in ((candidate.FLOW, self.new_flow + b"extra = True\n"),
                              (candidate.PACKAGED_GUIDE, b"other")):
            with self.subTest(path=path):
                candidate.git("reset", "--hard", self.base)
                self.write(candidate.LOCK, b'{"driver":{"tag":"0.4.0"},"emhass":{"tag":"v1.2.4"}}\n')
                self.write(candidate.MANIFEST, b'{"version":"0.6.25b1"}\n')
                self.write(candidate.FLOW, self.new_flow)
                self.write(self.notes, b"EMHASS bijgewerkt.\n")
                self.write(path, content)
                candidate.git("add", "--all")
                self.artifact.mkdir(exist_ok=True)
                changes = candidate.git("diff", "--cached", "--binary", "--full-index", "--no-renames")
                (self.artifact / "candidate.patch").write_bytes(changes)
                with self.assertRaisesRegex(ValueError, "config_flow|handleiding"):
                    self.publish_from_clean_base()
                self.assertEqual(Path(candidate.FLOW).read_bytes(), self.old_flow)
                self.assertEqual(self.remote, {"refs/heads/main": self.base})

    def test_no_driver_changes_in_automatic_candidate(self):
        for name in ("driver/alphaess_modbus_vitapower/control.py", "driver/vingerafdrukken.json",
                     "driver_nl/alphaess_modbus_vitapower/control.py", "custom_components/vitapower_setup/driver/control.py",
                     "custom_components/vitapower_setup/bundle.zip", "custom_components/vitapower_setup/sensor.py",
                     "custom_components/vitapower_setup/www/vitapower-plan-card.js", "docs/driver.md", "docs/compatibiliteit.md"):
            self.assertFalse(candidate.allowed(name))
        self.write(candidate.LOCK, b'{"driver":{"tag":"0.4.1"},"emhass":{"tag":"v1.2.4"}}\n')
        with self.assertRaisesRegex(ValueError, "alleen EMHASS"):
            candidate.prepare(self.artifact)
        self.assertFalse(self.artifact.exists())

    def test_rejects_workflow_in_artifact_even_if_builder_is_bypassed(self):
        self.write(".github/workflows/ander.yml", b"name: ander\n")
        candidate.git("add", "--all")
        self.artifact.mkdir()
        changes = candidate.git("diff", "--cached", "--binary", "--full-index", "--no-renames")
        (self.artifact / "candidate.patch").write_bytes(changes)
        with self.assertRaisesRegex(ValueError, r"\.github/workflows/ander\.yml"):
            self.publish_from_clean_base()
        self.assertEqual(self.remote, {"refs/heads/main": self.base})


if __name__ == "__main__":
    unittest.main()
