"""Release transitions in disposable directories with synthetic release subjects and drivers."""
import hashlib
from datetime import date
import json
from pathlib import Path
import re
import runpy
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import prepare_dependency_update as dependency
import prepare_upstream_release as release
import upstream_ci as ci


class UpstreamReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_stale_driver_candidates_are_rejected_before_any_write(self):
        pins = {key: {"repository": repo, "tag": "0.4.0", "sha": "a" * 40}
                for key, repo in dependency.REPOSITORIES.items()}
        directory = self.root / "tools"
        directory.mkdir()
        release.save_json(directory / "upstream.json", pins)
        candidate = {**pins, "driver": {**pins["driver"], "tag": "0.4.1", "sha": "b" * 40}}
        changes = [{"component": "driver", "old_tag": "0.4.0", "new_tag": "0.4.1",
                    "old_sha": "a" * 40, "new_sha": "b" * 40}]
        release.save_json(directory / "candidate.json", candidate)
        release.save_json(directory / "changes.json", changes)
        with patch.object(dependency, "ROOT", self.root), patch.object(dependency.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "onsmam"):
                dependency.prepare(directory / "candidate.json", directory / "changes.json")
            for driver in (None, self.root):
                with self.assertRaisesRegex(ValueError, "onsmam"):
                    release.prepare(self.root, changes, candidate, driver)
            run.assert_not_called()
        self.assertEqual(release.read_json(directory / "upstream.json"), pins)

    def test_ci_for_emhass_only_does_not_fetch_driver(self):
        before = release.read_json(ROOT / ci.LOCK)
        after = {**before, "emhass": {**before["emhass"], "tag": "v100.0.0", "sha": "a" * 40}}
        (self.root / "tools").mkdir()
        release.save_json(self.root / ci.LOCK, after)
        git_results = [b"tools/upstream.json", json.dumps(before).encode(), b"tools/upstream.json\0README.md\0"]
        with patch.object(ci, "ROOT", self.root), patch.object(ci, "git", side_effect=git_results), \
             patch.object(ci, "verify_driver") as driver, patch.object(ci, "verify_emhass") as planner:
            ci.verify("f" * 40)
            driver.assert_not_called()
            planner.assert_called_once()

    def test_shadow_module_changes_check_the_planner_without_fetching_drivers(self):
        lock = (ROOT / ci.LOCK).read_bytes()
        for name in ("plan_shadow.py", "resume_shadow.py", "queue_shadow.py"):
            result = [b"tools/upstream.json", lock, ("planner/" + name + "\0").encode()]
            with self.subTest(name=name), patch.object(ci, "git", side_effect=result), \
                    patch.object(ci, "verify_driver") as driver, patch.object(ci, "verify_emhass") as planner:
                ci.verify("f" * 40)
                driver.assert_not_called()
                planner.assert_called_once()

    def test_stays_on_beta_channel(self):
        today = date(2026, 12, 31)
        self.assertEqual(release.next_beta("0.5.0b9", today), "0.5.0b10")
        self.assertEqual(release.next_beta("1.1.4", today), "1.1.5b1")
        with self.assertRaises(ValueError):
            release.next_beta("latest", today)

    def test_calendar_beta_starts_over_each_month_and_year(self):
        jan = date(2027, 1, 1)
        self.assertEqual(release.next_beta("0.7.0b10", jan), "2027.1.0b1")
        self.assertEqual(release.next_beta("0.6.15", jan), "2027.1.0b1")
        self.assertEqual(release.next_beta("0.6.16b2", jan), "2027.1.0b1")
        self.assertEqual(release.next_beta("2027.1.0b9", jan), "2027.1.0b10")
        self.assertEqual(release.next_beta("2027.1.0", jan), "2027.1.1b1")
        self.assertEqual(release.next_beta("2027.9.2b1", date(2027, 10, 1)), "2027.10.0b1")
        self.assertEqual(release.next_beta("2027.12.2", date(2028, 1, 1)), "2028.1.0b1")
        with self.assertRaises(ValueError):
            release.next_beta("2027.2.0", jan)

    def test_actual_publish_step_validates_calendar_before_writing_notes(self):
        dec, jan = date(2026, 12, 31), date(2027, 1, 1)
        for today, version, accepted in (
            (dec, "0.6.15", True), (dec, "2027.1.0b1", False), (dec, "2027.1.0", False),
            (jan, "2027.1.0b1", True), (jan, "2027.1.0", True), (jan, "0.6.16", False),
            (jan, "0.7.0b10", True), (jan, "0.7.0b11", False), (jan, "0.7.0", False),
            (date(2027, 1, 2), "0.7.0b10", False),
            (jan, "2027.01.0", False), (jan, "2027.1.0b0", False), (jan, "2027.13.0", False),
            (jan, "2027.0.0", False), (jan, "2027.1.0-rc1", False), (jan, "2027.2.0", False),
        ):
            notes, out = self.root / (version + ".md"), self.root / (today.isoformat() + "-" + version + ".txt")
            notes.write_text("Uitgave", encoding="utf-8")
            argv = ["tool", "--github-notes", str(notes), "--output", str(out)]
            with self.subTest(version=version, today=today), patch.object(release, "release_date", return_value=today), \
                 patch.object(sys, "argv", argv):
                if accepted:
                    release.main()
                    body = out.read_text(encoding="utf-8")
                    if today == dec:
                        self.assertEqual(body, "Uitgave")
                    else:
                        self.assertEqual(body.count("> [!WARNING]"), 1)
                        self.assertIn(f"/blob/v{version}/docs/bijwerken.md", body)
                        self.assertEqual(body.rsplit("\n\n", 1)[-1], "Uitgave")
                else:
                    with self.assertRaises(ValueError):
                        release.main()
                    self.assertFalse(out.exists())

    def test_readme_keeps_each_stable_release_once_in_numeric_order(self):
        # The latest stable release must be above the dashboard, earlier releases below.
        stable = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
        versions = [p.stem for p in (ROOT / "docs/releases").glob("*.md")
                    if stable.fullmatch(p.stem) and release.parts(p.stem) >= (0, 6, 14, 0)]
        expected = sorted(versions, key=release.parts, reverse=True)
        self.assertIn("0.6.14", expected)
        lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        start, end, dashboard = "<!-- vp-news:start -->", "<!-- vp-news:end -->", "## Zo ziet het dashboard eruit"
        for marker in (start, end, dashboard):
            self.assertEqual(lines.count(marker), 1, marker)
        first, last, examples = (lines.index(marker) for marker in (start, end, dashboard))
        headings = [(i, m[1]) for i, line in enumerate(lines)
                    if (m := re.match(rf"^## Nieuw in ({stable.pattern})(?:\s|$)", line))]
        old_news = [i for i, version in headings if version == "0.6.13"]
        self.assertEqual(len(old_news), 1, "0.6.13")
        archive = old_news[0]
        self.assertTrue(first < last < examples < archive)
        news = [(i, version) for i, version in headings if release.parts(version) >= (0, 6, 14, 0)]
        self.assertEqual([version for _, version in news], expected)
        self.assertTrue(first < news[0][0] < last, expected[0])
        for i, version in news[1:]:
            self.assertTrue(examples < i < archive, version)

    def test_migration_notice_is_prominent_and_reused_for_later_versions(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        start, end = "<!-- vp-migration:start -->", "<!-- vp-migration:end -->"
        self.assertLess(readme.index(end), readme.index("<!-- vp-news:start -->"))
        block = readme.split(start, 1)[1].split(end, 1)[0].strip()
        for term in ("> [!WARNING]", "🟠", "0.6.24", "configuration.yaml", "back-up",
                     "VitaPower automatisch bijwerken", "AlphaESS VitaPower (Modbus)",
                     "/local/vitapower-plan-card.js", "Statistics Graph Chart Card"):
            self.assertIn(term, block)
        published = ROOT / "docs/releases/0.6.26.md"
        self.assertEqual(release.github_notes(published), published.read_text(encoding="utf-8"))
        self.assertNotIn("[!WARNING]", release.release_notes("0.6.25", []))
        for version in ("0.6.26", "0.6.27b1", "2027.1.0", "2027.1.1b1"):
            with self.subTest(version=version):
                path = self.root / f"{version}.md"
                expected = block.replace("](docs/", f"]({release.REPO}/blob/v{version}/docs/")
                generated = release.release_notes(version, [])
                self.assertIn(expected, generated)
                if "b" in version:
                    self.assertLess(generated.index("**Bètaversie.**"), generated.index(expected))
                for body in (generated, "## Uitgave\n\nHandmatige tekst\n", "x" * 101_000):
                    path.write_text(body, encoding="utf-8")
                    result = release.github_notes(path)
                    self.assertEqual(result.count(expected), 1)
                    self.assertLess(result.index(expected), 320)
                    self.assertLessEqual(len(result.encode()), 100_000)
                    if "Handmatige tekst" in body:
                        self.assertIn("Handmatige tekst", result)
        self.assertNotIn("[!WARNING]", release.with_migration_notice("Historisch", "0.6.25"))

    def test_migration_notice_can_be_retired_but_not_partially_removed(self):
        path = self.root / "README.md"
        with patch.object(release, "ROOT", self.root):
            path.write_text("Zonder tijdelijke melding", encoding="utf-8")
            self.assertEqual(release.with_migration_notice("Intro", "2027.2.0"), "Intro")
            path.write_text("<!-- vp-migration:start -->", encoding="utf-8")
            with self.assertRaises(ValueError):
                release.with_migration_notice("Intro", "2027.2.0")

    def test_beta_notes_preserve_stable_intro_badges_and_news(self):
        path = self.root / "README.md"
        prefix = "Installatieknop en aankondiging **2027.1.0**\n"
        suffix = "\nDownloadbadge\n<!-- vp-news:start -->\nNieuw in **0.6.15**\n<!-- vp-news:end -->\n"
        path.write_text(prefix + "De huidige pakketversie is **0.6.15**." + suffix, encoding="utf-8")
        for old, new in (("0.6.15", "2027.1.0b1"), ("2027.1.0b1", "2027.1.0b2"), ("2027.1.0b2", "2027.1.0")):
            release.update_docs(self.root, old, new, [])
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith(prefix + f"De huidige pakketversie is **{new}**."))
            self.assertTrue(text.endswith(suffix))
            self.assertEqual("Bèta voor handmatige installatie" in text, "b" in new)
            self.assertNotIn(f"docs/releases/{old}.md", text)

    def test_workflow_publishes_betas_as_prereleases_after_calendar_check(self):
        workflow = (ROOT / ".github/workflows/controle.yml").read_text(encoding="utf-8")
        self.assertIn("if: github.event_name == 'push' && github.repository == 'JA16122000/vitapower-emhass-nl' "
                      "&& github.ref == 'refs/heads/beta/0.6.19b1'", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn('needs: [controle, hacs, hassfest]', workflow)
        self.assertIn('[[ "$version" == "0.6.19b1" && "$GITHUB_REF" == "refs/heads/beta/$version" ]]', workflow)
        for branch in ("0.6.19b2", "0.6.19b3", "0.6.19b4"):
            self.assertNotIn(f"refs/heads/beta/{branch}", workflow)
        version = release.read_json(ROOT / release.MANIFEST)["version"]
        self.assertEqual(release.release_tag(version), f"v{version}")
        self.assertTrue((ROOT / "docs/releases" / f"{version}.md").is_file())
        self.assertEqual(release.read_json(ROOT / "driver_nl" / release.DOMAIN / "manifest.json")["version"], "0.6.22")
        self.assertIn('flags=(--prerelease --latest=false)', workflow)
        self.assertIn('.prerelease == true and .draft == false', workflow)
        self.assertIn('git/ref/tags/$tag', workflow)
        self.assertIn('releases/latest', workflow)
        self.assertIn('"${flags[@]}" --title', workflow)
        self.assertLess(workflow.index('--github-notes "$notes"'), workflow.index('gh release create "$tag"'))
        self.assertNotIn('flags+=(--latest)', workflow)

    def test_distribution_snapshot_uses_deployed_bytes_and_version(self):
        archive = self.root / release.INSTALLER
        with ZipFile(archive, "w") as z:
            z.writestr(release.MANIFEST.as_posix(), b'{"version":"0.5.0b1"}')
            z.writestr("packages/demo.yaml", b"demo: 1\n")
        hashes = release.installed_hashes(archive, "0.5.0b1")
        self.assertEqual(hashes["packages/demo.yaml"], hashlib.sha256(b"demo: 1\n").hexdigest())
        with self.assertRaises(ValueError):
            release.installed_hashes(archive, "0.5.0b2")

    def test_source_monitor_points_to_the_packaged_driver(self):
        guide = (ROOT / ".github/BRONBEWAKING.md").read_text(encoding="utf-8")
        driver = release.MANIFEST.parent / "driver"
        self.assertIn(f"`{driver.as_posix()}`", guide)
        self.assertTrue((ROOT / driver / "control.py").is_file())
        self.assertIn("driver/control.py", release.read_json(ROOT / "tools/integratiebestanden.json"))

    def test_changelog_uses_release_tag_but_keeps_plain_version_in_filename(self):
        for version, tag in (("0.6.19b1", "0.6.19b1"), ("0.6.20", "0.6.20"), ("0.6.24", "v0.6.24"),
                             ("0.6.25b1", "v0.6.25b1"), ("2027.1.0b1", "v2027.1.0b1"), ("2027.1.0", "v2027.1.0")):
            with self.subTest(version=version):
                notes = release.release_notes(version, [])
                docs = f"{release.REPO}/blob/{tag}/docs"
                self.assertIn(f"]({docs}/driver.md)", notes)
                self.assertIn(f"]({docs}/bijwerken.md)", notes)
                if tag.startswith("v"):
                    self.assertIn("HACS", notes)
                    self.assertNotIn("afzonderlijke [driverprocedure]", notes)
                path = self.root / f"{version}.md"
                path.write_text(notes + "x" * 100_001, encoding="utf-8")
                self.assertIn(f"]({docs}/releases/{version}.md)", release.github_notes(path))

    def test_release_keeps_all_changes_and_links_full_document_for_long_api_body(self):
        subjects = [f"Wijziging {i}: " + "bijzonderheden " * 7 for i in range(1300)]
        row = {"component": "emhass", "old_tag": "v0.19.0", "new_tag": "v0.19.1", "summary": subjects,
               "url": "https://example.org/release", "compare_url": "https://example.org/compare"}
        note = release.release_notes("0.5.0b2", [row])
        self.assertTrue(all(s in note for s in subjects))
        path = self.root / "0.5.0b2.md"
        path.write_text(note, encoding="utf-8")
        body = release.github_notes(path)
        self.assertIn("v0.19.1", body)
        self.assertIn("blob/0.5.0b2/docs/releases/0.5.0b2.md", body)
        self.assertLess(len(body.encode()), 100_000)
        path.write_text("Een korte handmatige uitgave.\n", encoding="utf-8")
        self.assertEqual(release.github_notes(path), "Een korte handmatige uitgave.\n")

    def test_stock_and_guarded_upgrade_keep_exact_old_backup_and_reject_modified_staging(self):
        packaged = self.root / "driver" / release.DOMAIN
        packaged.mkdir(parents=True)
        manager_path = packaged.parent / "beheer.py"
        shutil.copyfile(ROOT / "driver/beheer.py", manager_path)
        manifest = {"domain": release.DOMAIN, "version": "0.4.0"}
        release.save_json(packaged / "manifest.json", manifest)
        (packaged / "retired.py").write_bytes(b"# old\n")
        (packaged / "control.py").write_bytes(b"# patched\n")
        (packaged / "WIJZIGINGEN.txt").write_bytes(b"Lokale wijzigingen\n")
        old_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in packaged.iterdir()}
        catalogue = self.root / release.CATALOGUE
        release.save_json(catalogue, {"guarded": old_hashes, "stock_04": {}, "stock_03": {}, "reference_guard": {}})
        cfg = self.root / "config"
        cfg.mkdir()
        (cfg / "configuration.yaml").touch()
        original = runpy.run_path(str(manager_path))
        old_label = original["GUARDED"]
        self.assertEqual(original["apply"](cfg, "install")[0], old_label)

        stock_root = self.root / "new"
        stock = stock_root / "custom_components" / release.DOMAIN
        stock.mkdir(parents=True)
        manifest["version"] = "0.4.1"
        release.save_json(stock / "manifest.json", manifest)
        release.save_json(packaged / "manifest.json", manifest)
        (stock / "control.py").write_bytes(b"# stock 041\n")
        (packaged / "control.py").write_bytes(b"# patched 041\n")
        (packaged / "retired.py").unlink()
        release.update_driver_catalogue(self.root, stock_root, {"tag": "0.4.0"}, {"tag": "0.4.1"})
        new = runpy.run_path(str(manager_path))
        self.assertEqual(new["fingerprints"]()[old_label], old_hashes)
        self.assertEqual(new["identify"](stock, new["fingerprints"]()), "0.4.1 standaard")
        # An exact retired file can remain in the staged CLI folder after an in-place update.
        (packaged / "retired.py").write_bytes(b"# old\n")
        state, backup, _ = new["apply"](cfg, "install")
        self.assertEqual(state, new["GUARDED"])
        self.assertFalse((cfg / "custom_components" / release.DOMAIN / "retired.py").exists())
        self.assertEqual(new["apply"](cfg, "restore", backup)[0], old_label)
        (packaged / "retired.py").write_bytes(b"# locally modified\n")
        with self.assertRaisesRegex(ValueError, "onvolledig of gewijzigd"):
            new["apply"](cfg, "install")
