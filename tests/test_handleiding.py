"""Controleer de complete, lokale eerste-keerervaring vanuit de installatie-ZIP."""
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Guide(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls, self.ids, self.blocks = [], [], []
        self.active = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "a":
            self.urls.append(attrs.get("href", ""))
        if tag == "pre":
            self.active = []

    def handle_data(self, data):
        if self.active is not None:
            self.active.append(data)

    def handle_endtag(self, tag):
        if tag == "pre":
            self.blocks.append("".join(self.active).strip())
            self.active = None


class GuideTest(unittest.TestCase):
    def test_offline_reader_can_find_and_copy_entire_card(self):
        guide = Guide()
        guide.feed((ROOT / "handleiding/index.html").read_text())
        self.assertEqual(len(guide.ids), len(set(guide.ids)))
        self.assertIn("vereisten", guide.ids)
        self.assertIn("dashboard", guide.ids)
        self.assertIn("driver", guide.ids)
        for url in guide.urls:
            if url.startswith("#"):
                self.assertIn(url[1:], guide.ids)
            else:
                self.assertTrue(url.startswith(("https://", "http://")), url)
        for card in (ROOT / "dashboard/kaarten").glob("*.yaml"):
            self.assertIn(card.read_text().strip(), guide.blocks, card.name)
        buttons = (ROOT / "dashboard/kaarten/bediening.yaml").read_text().strip()
        self.assertIn(buttons, (ROOT / "README.md").read_text())
