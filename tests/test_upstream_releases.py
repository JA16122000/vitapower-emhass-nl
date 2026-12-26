"""Release discovery is independent of the host and never contacts real upstreams here."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
spec = importlib.util.spec_from_file_location("upstream_releases", TOOLS / "upstream_releases.py")
upstream = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upstream)


class ReleaseDiscovery(unittest.TestCase):
    def setUp(self):
        checked_in = json.loads((TOOLS / "upstream.json").read_text(encoding="utf-8"))
        self.assertEqual(checked_in.keys(), upstream.REPOSITORIES.keys())
        for key, pin in checked_in.items():
            self.assertEqual(pin["repository"], upstream.REPOSITORIES[key])
            upstream.version(pin["tag"])
            upstream.commit_sha(pin["sha"])
        self.base = {}
        self.api = {}
        for index, (key, repo) in enumerate(upstream.REPOSITORIES.items(), start=1):
            sha = str(index) * 40
            self.base[key] = {"repository": repo, "tag": "v1.2.3", "sha": sha}
            self.api[repo] = {
                "releases/latest": {"tag_name": "v1.2.3", "draft": False, "prerelease": False},
                "git/ref/tags/v1.2.3": {"ref": "refs/tags/v1.2.3", "object": {"type": "commit", "sha": sha}},
            }

    def fetch(self, repo, endpoint):
        return self.api[repo][endpoint]

    def test_current_versions_make_an_empty_change_list(self):
        self.assertEqual(upstream.discover(self.base, self.fetch), (self.base, []))

    def add_release(self, key, sha):
        old = self.base[key]
        records = self.api[old["repository"]]
        records["releases/latest"]["tag_name"] = "v1.2.4"
        records["git/ref/tags/v1.2.4"] = {"ref": "refs/tags/v1.2.4", "object": {"type": "commit", "sha": sha}}
        if key != "driver":
            records[f"compare/{old['sha']}...{sha}?per_page=100&page=1"] = {
                "status": "ahead", "total_commits": 1, "commits": [{"sha": sha, "commit": {"message": key}}]}

    def test_new_driver_is_only_a_reference_in_the_log_and_actions_summary(self):
        original = self.base["driver"].copy()
        self.add_release("driver", "a" * 40)
        with tempfile.TemporaryDirectory() as root:
            summary = Path(root) / "summary.md"
            output = io.StringIO()
            with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)), redirect_stdout(output):
                candidate, changes = upstream.discover(self.base, self.fetch, reference=upstream.reference_notice)
            for message in (summary.read_text(encoding="utf-8"), output.getvalue()):
                for term in ("v1.2.3", "v1.2.4", "VitaPower NL", "meerwaarde", "regressies",
                             f"https://github.com/{original['repository']}/compare/{original['sha']}...{'a'*40}"):
                    self.assertIn(term, message)
        self.assertEqual(changes, [])
        self.assertEqual(candidate["driver"], original)
        self.assertEqual(self.base["driver"], original)

    def test_planner_releases_continue_with_changed_or_unavailable_driver(self):
        self.add_release("driver", "a" * 40)
        self.add_release("emhass", "b" * 40)
        self.add_release("emhass_app", "c" * 40)
        for offline in (False, True):
            def fetch(repo, path):
                if offline and repo == self.base["driver"]["repository"]:
                    raise OSError("unavailable")
                return self.fetch(repo, path)
            signals = []
            candidate, changes = upstream.discover(self.base, fetch, reference=signals.append)
            self.assertEqual(len(signals), 1)
            self.assertIn("handmatig" if offline else "meerwaarde", signals[0])
            self.assertEqual(candidate["driver"], self.base["driver"])
            self.assertEqual(candidate["emhass"]["sha"], "b" * 40)
            self.assertEqual(candidate["emhass_app"]["sha"], "c" * 40)
            self.assertEqual([c["component"] for c in changes], ["emhass", "emhass_app"])
        self.api[self.base["emhass"]["repository"]]["releases/latest"]["prerelease"] = True
        with self.assertRaisesRegex(ValueError, "stabiele release"):
            upstream.discover(self.base, self.fetch, reference=signals.append)

    def test_an_app_release_is_independent_and_commits_from_intervening_versions_are_included(self):
        app = self.base["emhass_app"]
        records = self.api[app["repository"]]
        sha, annotated = "b" * 40, "c" * 40
        records["releases/latest"]["tag_name"] = "v1.4.1"
        records["git/ref/tags/v1.4.1"] = {"ref": "refs/tags/v1.4.1", "object": {"type": "tag", "sha": annotated}}
        records[f"git/tags/{annotated}"] = {"object": {"type": "commit", "sha": sha}}
        compare = f"compare/{app['sha']}...{sha}?per_page=100&page="
        records[compare + "1"] = {"status": "ahead", "total_commits": 2, "commits": [{
            "sha": "f" * 40, "commit": {"message": "Ondersteun voorspellingen\nMeer details."},
        }]}
        records[compare + "2"] = {"status": "ahead", "total_commits": 2, "commits": [{
            "sha": sha, "commit": {"message": "Herstel app-installatie"},
        }]}
        candidate, changes = upstream.discover(self.base, self.fetch)
        self.assertEqual(candidate["emhass"], self.base["emhass"])
        self.assertEqual(candidate["emhass_app"]["sha"], sha)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["summary"], ["Ondersteun voorspellingen", "Herstel app-installatie"])
        self.assertIn(f"/compare/{app['sha']}...{sha}", changes[0]["compare_url"])

    def test_retagged_or_older_releases_require_review(self):
        repo = self.base["driver"]["repository"]
        records = self.api[repo]
        records["git/ref/tags/v1.2.3"]["object"]["sha"] = "d" * 40
        with self.assertRaisesRegex(ValueError, "verplaatst"):
            upstream.discover(self.base, self.fetch)
        records["git/ref/tags/v1.2.3"]["object"]["sha"] = self.base["driver"]["sha"]
        records["releases/latest"]["tag_name"] = "v1.1.9"
        with self.assertRaisesRegex(ValueError, "vervangt"):
            upstream.discover(self.base, self.fetch)

    def test_prerelease_is_never_accepted_as_stable(self):
        records = self.api[self.base["driver"]["repository"]]
        records["releases/latest"].update(tag_name="v1.4.0", prerelease=True)
        with self.assertRaisesRegex(ValueError, "stabiele release"):
            upstream.discover(self.base, self.fetch)

    def test_broken_api_or_divergent_history_raises(self):
        def offline(repo, endpoint):
            raise OSError("offline")
        with self.assertRaises(OSError):
            upstream.discover(self.base, offline)
        for status in ("behind", "diverged"):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "bouwt niet voort"):
                upstream.commit_summaries(lambda *_: {"status": status}, "a/b", "a" * 40, "b" * 40)

    def test_contributor_text_cannot_emit_mentions_images_or_html(self):
        text = upstream.subject_for_markdown("@team ![klik](https://example.org/x) <mark>a</mark> \u202ehallo\nverborgen tekst")
        for needle in ("@team", "![klik]", "https://", "<mark>", "\u202e", "verborgen tekst"):
            self.assertNotIn(needle, text)
        self.assertIn("hallo", text)
