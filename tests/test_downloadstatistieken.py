"""Offline proeven voor de downloadtellers van de Marktplaats-ZIP."""

import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "downloadstatistieken.py"
spec = importlib.util.spec_from_file_location("downloadstatistieken", SCRIPT)
stats = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stats)


def release(n, downloads=None, **overrides):
    item = {
        "id": n, "tag_name": f"0.6.{n}", "draft": False, "prerelease": False,
        "published_at": f"2026-12-{n:02d}T16:45:00Z",
        "assets": [{"name": "voorbeeld.zip", "download_count": 999, "state": "uploaded"}],
    }
    if downloads is not None:
        item["assets"].append({"name": stats.ASSET, "state": "uploaded", "download_count": downloads})
    return {**item, **overrides}


class DownloadStatistics(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "resultaat"
        self.request = self.enterContext(patch.object(stats, "urlopen"))

    def respond(self, *pages):
        self.request.side_effect = [io.BytesIO(json.dumps(p).encode()) for p in pages]

    def csv_rows(self):
        with (self.out / "downloads.csv").open(encoding="utf-8", newline="") as data:
            return list(csv.DictReader(data))

    def badge(self, name):
        root = ElementTree.parse(self.out / name).getroot()
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        return root.attrib["aria-label"]

    def test_manual_migration_tag_preserves_assets_and_does_not_double_prefix(self):
        self.respond([release(21, 9), release(24, 7, tag_name="v0.6.24"),
                      release(25, 3, tag_name="v2027.1.0b1", prerelease=True)])
        stats.generate(self.out, "v0.6.24")
        self.assertEqual(self.badge("totaal.svg"), "downloads 19")
        self.assertEqual(self.badge("laatste.svg"), "downloads 0.6.24 7")
        self.assertEqual(self.badge("stabiel.svg"), "stabiel v0.6.24")
        self.assertIn("releases/tag/v0.6.24)", (self.out / "README.md").read_text(encoding="utf-8"))
        self.assertGreater(stats.version_key("v2027.1.0"), stats.version_key("v0.6.24"))
        self.assertFalse(stats.version_key("vv0.6.24"))

    def test_all_pages_and_latest_stable(self):
        self.respond(
            [release(1), release(7, 9000, draft=True)],
            [release(2, 0), release(5, 345, tag_name="0.6.4b1", prerelease=True)],
            [release(3, 1000)],
        )
        args = [str(SCRIPT), "--output", str(self.out), "--require-version", "0.6.3"]
        with patch.object(stats, "PAGE_SIZE", 2), patch.dict(os.environ, {"GH_TOKEN": "test"}), patch("sys.argv", args):
            stats.main()
        self.assertEqual(self.request.call_count, 3)
        for i, call in enumerate(self.request.call_args_list, 1):
            req = call.args[0]
            self.assertTrue(req.full_url.endswith(f"releases?per_page=2&page={i}"))
            self.assertEqual(req.get_header("Authorization"), "Bearer test")
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"README.md", "downloads.csv", "totaal.svg", "laatste.svg", "stabiel.svg", "tikkie.svg"})
        rows = self.csv_rows()
        self.assertEqual([r["versie"] for r in rows], ["0.6.4b1", "0.6.3", "0.6.2", "0.6.1"])
        self.assertEqual([r["downloads"] for r in rows], ["345", "1000", "0", "onbekend"])
        self.assertEqual(rows[0]["kanaal"], "bèta")
        self.assertEqual(rows[1]["publicatie_utc"], "2026-12-03T16:45:00Z")
        self.assertEqual(self.badge("totaal.svg"), "downloads 1.345")
        self.assertEqual(self.badge("laatste.svg"), "downloads 0.6.3 1.000")
        self.assertEqual(self.badge("stabiel.svg"), "stabiel v0.6.3")
        self.assertEqual(self.badge("tikkie.svg"), "Steun via Tikkie")
        doc = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("](downloads.csv)", doc)
        self.assertIn("releases/tag/0.6.1)", doc)
        self.assertIn("| onbekend |", doc)
        self.assertIn("| 0 |", doc)

    def test_beta_counts_only_in_total_and_own_download_row(self):
        self.respond([release(20, 3, tag_name="0.6.19b2", prerelease=True),
                      release(19, 2, tag_name="0.6.19b1", prerelease=True), release(18, 13)])
        args = [str(SCRIPT), "--output", str(self.out), "--require-version", "0.6.18"]
        with patch.dict(os.environ, {"GH_TOKEN": "test"}), patch("sys.argv", args):
            stats.main()
        self.assertEqual(self.badge("totaal.svg"), "downloads 18")
        self.assertEqual(self.badge("laatste.svg"), "downloads 0.6.18 13")
        self.assertEqual(self.badge("stabiel.svg"), "stabiel v0.6.18")
        self.assertEqual([(row["versie"], row["kanaal"], row["downloads"]) for row in self.csv_rows()[:2]],
                         [("0.6.19b2", "bèta", "3"), ("0.6.19b1", "bèta", "2")])

    def test_readme_buttons_use_published_github_images(self):
        root = SCRIPT.parents[1]
        readme = (root / "README.md").read_text(encoding="utf-8")
        workflow = (root / ".github/workflows/downloads.yml").read_text(encoding="utf-8")
        staged = next(line.split(" add -- ")[1].split() for line in workflow.splitlines() if " add -- " in line)
        images = f"https://raw.githubusercontent.com/{stats.REPOSITORY}/downloadstatistieken"
        self.assertIn(f"[![Stabiele versie]({images}/stabiel.svg)](https://github.com/{stats.REPOSITORY}/releases/latest)", readme)
        self.assertIn(f"[![Steun de ontwikkeling via Tikkie]({images}/tikkie.svg)](https://tikkie.me/pay/", readme)
        self.respond([release(1, 3, tag_name="0.6.16"), release(2, 4, tag_name="2027.1.0b1")])
        stats.generate(self.out)
        self.assertEqual(self.badge("stabiel.svg"), "stabiel v0.6.16")
        for file in self.out.glob("*.svg"):
            self.assertIn(file.name, staged)
            self.assertIn(f"]({images}/{file.name})", readme)
            svg = ElementTree.parse(file).getroot()
            self.assertEqual(svg.findtext("{http://www.w3.org/2000/svg}title"), svg.attrib["aria-label"])
            self.assertEqual(svg.attrib["height"], "22")
            self.assertNotRegex(file.read_text(encoding="utf-8"), r"<script|href=|https://")

    def test_exact_page_boundary_and_no_historical_asset(self):
        self.respond([release(1), release(2, assets=[])], [])
        with patch.object(stats, "PAGE_SIZE", 2), patch.dict(os.environ, {}, clear=True):
            stats.generate(self.out)
        self.assertEqual(self.request.call_count, 2)
        self.assertIsNone(self.request.call_args.args[0].get_header("Authorization"))
        self.assertEqual(self.badge("totaal.svg"), "downloads onbekend")
        self.assertEqual(self.badge("laatste.svg"), "downloads 0.6.2 onbekend")

    def test_calendar_order_and_beta_badge_despite_mislabel_or_republication(self):
        # Old releases can have a more recent publication time than new ones.
        self.respond([
            release(10, 1, tag_name="0.6.15"),
            release(9, 2, tag_name="2027.1.0b1"),
            release(8, 3, tag_name="2027.1.0"),
            release(7, 4, tag_name="2027.9.11"),
            release(6, 5, tag_name="2027.10.0b2"),
            release(5, 6, tag_name="2027.10.0b10", prerelease=True),
            release(4, 7, tag_name="2027.10.0"),
            release(3, 8, tag_name="2027.12.1"),
            release(2, 9, tag_name="2028.1.0b1"),
            release(1, 10, tag_name="2028.1.0", prerelease=True),
        ])
        stats.generate(self.out, "2028.1.0b1")
        rows = self.csv_rows()
        self.assertEqual([r["versie"] for r in rows],
                         ["2028.1.0", "2028.1.0b1", "2027.12.1", "2027.10.0", "2027.10.0b10",
                          "2027.10.0b2", "2027.9.11", "2027.1.0", "2027.1.0b1", "0.6.15"])
        self.assertEqual([r["kanaal"] for r in rows[:3]], ["bèta", "bèta", "stabiel"])
        self.assertEqual(self.badge("laatste.svg"), "downloads 2027.12.1 8")
        self.assertEqual(self.badge("stabiel.svg"), "stabiel v2027.12.1")
        self.assertEqual(self.badge("totaal.svg"), "downloads 55")

    def test_only_betas_and_unknown_tags_do_not_claim_stable_badge(self):
        self.respond([release(1, 1, tag_name="2027.1.0b1"), release(2, 2, tag_name="2027.13.0"),
                      release(3, 3, tag_name="0.3.0-beta"), release(4, 4, tag_name="2027.2.0rc1")])
        stats.generate(self.out)
        self.assertEqual(self.badge("laatste.svg"), "downloads stabiel onbekend")
        self.assertEqual(self.badge("stabiel.svg"), "stabiel onbekend")
        self.assertEqual(self.badge("totaal.svg"), "downloads 10")

    def test_zero_and_untracked_newer_release(self):
        self.respond([release(1, 0), release(2)])
        stats.generate(self.out, "0.6.1")
        self.assertEqual(self.badge("totaal.svg"), "downloads 0")
        self.assertEqual(self.badge("laatste.svg"), "downloads 0.6.2 onbekend")

    def test_require_asset_never_replaces_previous_output_on_error(self):
        self.out.mkdir()
        doc = self.out / "README.md"
        doc.write_text("vorige telling", encoding="utf-8")
        for page in ([release(1)], [release(1, 5, draft=True)], [release(2, 1)], [], {"message": "rate limit"}):
            self.respond(page)
            with self.assertRaises(ValueError):
                stats.generate(self.out, "0.6.1")
            self.assertEqual(doc.read_text(encoding="utf-8"), "vorige telling")
            self.assertEqual(list(self.out.iterdir()), [doc])

    def test_overlapping_pages_fail_closed(self):
        self.respond([release(1, 2)], [release(1, 2)])
        with patch.object(stats, "PAGE_SIZE", 1), self.assertRaises(ValueError):
            stats.generate(self.out)
        self.assertFalse(self.out.exists())

    def test_invalid_counters_and_incomplete_uploads(self):
        for value in ("4", -1, 1.5, True):
            with self.assertRaises(ValueError):
                stats.parse_release(release(1, value))
        item = release(1, 1)
        item["assets"][-1]["state"] = "starter"
        with self.assertRaises(ValueError):
            stats.parse_release(item)
        item["assets"][-1]["state"] = "uploaded"
        item["assets"].append(item["assets"][-1])
        with self.assertRaises(ValueError):
            stats.parse_release(item)

    def test_unsafe_names_rejected_and_xml_escaped(self):
        for tag in ("=1+1", "<b>test", "bad|cell", "x\nrow", "+cmd", "@run", "-1"):
            with self.assertRaises(ValueError):
                stats.parse_release(release(1, tag_name=tag))
        label = 'test <&"'
        xml = ElementTree.fromstring(stats.badge(label, "1"))
        self.assertEqual(xml.attrib["aria-label"], label + " 1")
