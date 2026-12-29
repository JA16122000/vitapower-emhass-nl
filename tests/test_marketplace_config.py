"""Verify the manual examples without loading Home Assistant."""
import importlib.util
import json
from pathlib import Path
import unittest

from markdown_it import MarkdownIt
import yaml

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("manual_yaml",ROOT/"custom_components/vitapower_setup/marketplace_config.py")
manual=importlib.util.module_from_spec(spec)
spec.loader.exec_module(manual)


class Examples(unittest.TestCase):
    def test_monitor_only_shows_one_dashboard(self):
        yaml_text=manual.manual_yaml("monitor")
        doc=yaml.safe_load(yaml_text)
        self.assertEqual(list(doc),["lovelace"])
        card=doc["lovelace"]["dashboards"]["vitapower-accu"]
        self.assertEqual(card["filename"],"vitapower-monitor.yaml")
        self.assertEqual(card["mode"],"yaml")
        self.assertTrue(card["show_in_sidebar"])

    def test_guided_references_real_packages_exactly_once(self):
        yaml_text=manual.manual_yaml("guided")
        self.assertNotIn("extra_module_url",yaml_text)
        self.assertNotIn("/local/",yaml_text)
        doc=yaml.safe_load(yaml_text.replace("!include ",""))
        entries=doc["homeassistant"]["packages"]
        self.assertEqual(tuple(entries),manual.PACKAGES)
        self.assertEqual(len(entries),len(set(entries.values())))
        for path in entries.values():
            # The manual archive puts the optional adapters in packages/ too.
            src=ROOT / ("optional" if Path(path).stem in ("vitapower_tibber","vitapower_nordpool")
                        else "packages") / Path(path).name
            self.assertTrue(src.is_file(),path)
        self.assertIn("vitapower-dashboard.yaml",yaml_text)

    def test_invalid_mode_cannot_inject_paths(self):
        with self.assertRaises(KeyError):
            manual.manual_yaml("../other")
        self.assertFalse(hasattr(manual,"apply_config"))
        self.assertFalse(hasattr(manual,"prepare_config"))

    def test_wizard_examples_can_be_copied_from_rendered_markdown(self):
        component = ROOT / "custom_components/vitapower_setup"
        for f in (component / "strings.json", *sorted((component / "translations").glob("*.json"))):
            steps = json.loads(f.read_bytes())["config"]["step"]
            for step in ("user", "planner", "review", "install"):
                with self.subTest(file=f.name, step=step):
                    self.assertNotIn(r"\n", steps[step]["description"])
            for mode in ("guided", "monitor"):
                with self.subTest(file=f.name, mode=mode):
                    example = manual.manual_yaml(mode)
                    text = steps["install"]["description"].replace("{yaml}", example)
                    blocks = [t for t in MarkdownIt().parse(text) if t.type == "fence"]
                    self.assertEqual(len(blocks), 1)
                    self.assertEqual(blocks[0].info, "yaml")
                    self.assertEqual(blocks[0].content, example + "\n")
