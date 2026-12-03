"""Exercise HA YAML preservation, idempotence, package registration and rollback."""
import importlib.util
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vp_marketplace_config",
    ROOT/"custom_components/vitapower_setup/marketplace_config.py")
mc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mc)


class MarketplaceConfigTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.config = self.root/mc.CONFIG

    def install(self, mode="guided"):
        plan = mc.prepare_config(self.root, mode=mode)
        return mc.apply_config(self.root, plan)

    def test_empty_config_and_repeated_apply(self):
        plan = mc.prepare_config(self.root)
        self.assertFalse(self.config.exists())
        result = mc.apply_config(self.root, plan)
        self.assertEqual(result, {"changed": [mc.CONFIG], "backups": []})
        raw = self.config.read_text()
        for name in mc.PACKAGES:
            self.assertIn(name + '.yaml', raw)
        self.assertIn("vitapower-accu:", raw)
        self.assertIn(mc.MODULE, raw)
        self.assertEqual(mc.apply_config(self.root, plan)["changed"], [])
        self.assertEqual(self.install()["changed"], [])

    def test_monitor_then_upgrade_custom_dashboard_settings(self):
        original = "# leading comment\nfrontend:\n  themes: !include_dir_merge_named themes\n"
        self.config.write_text(original)
        monitor = self.install("monitor")
        self.assertEqual((self.root/monitor["backups"][0]).read_text(), original)
        current = self.config.read_text()
        self.assertIn(mc.DASHBOARD["monitor"], current)
        for omitted in ("extra_module_url:", "packages:", "!include \"packages/"):
            self.assertNotIn(omitted, current)
        self.config.write_text(current.replace("title: VitaPower", "title: Mijn accumeter # eigen titel"))
        self.install()
        changed = self.config.read_text()
        self.assertIn("title: Mijn accumeter # eigen titel", changed)
        self.assertIn(mc.DASHBOARD["guided"], changed)
        self.assertNotIn(mc.DASHBOARD["monitor"], changed)
        self.assertEqual(self.install("monitor")["changed"], [])

    def test_preserve_existing_yaml_tags_comments_newlines_and_secret_privacy(self):
        source = ("# hoofd\r\ndefault_config:\r\nhomeassistant:\r\n"
                  "    name: !secret huisnaam\r\n    packages:\r\n"
                  "        ander: !include 'mijn-pakket.yaml'  # mijn pakket\r\n"
                  "frontend:\r\n    extra_module_url:\r\n      - /local/ander.js # kaart\r\n"
                  "    themes: !include_dir_merge_named themes\r\n"
                  "lovelace:\r\n    dashboards:\r\n        mijn-pagina:\r\n"
                  "            mode: yaml\r\n            filename: eigen.yaml\r\n"
                  "            title: 'Eigen dashboard'\r\n"
                  "sensor: !include sensoren.yaml # end").encode()
        self.config.write_bytes(b"\xef\xbb\xbf"+source)
        preview = mc.prepare_config(self.root)
        self.assertNotIn("huisnaam", str(preview))
        result = mc.apply_config(self.root, preview)
        self.assertEqual((self.root/result["backups"][0]).read_bytes(), b"\xef\xbb\xbf"+source)
        raw = self.config.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf# hoofd"))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        for line in source.splitlines():
            self.assertIn(line, raw)
        self.assertEqual(self.install()["changed"], [])

    def test_empty_collections_and_trailing_comments(self):
        self.config.write_text("homeassistant: {} # leeg\nfrontend:\n  extra_module_url: [] # lijst\nlovelace: # behouden")
        self.install()
        after = self.config.read_text()
        for comment in ("# leeg","# lijst","# behouden"):
            self.assertIn(comment, after)
        self.assertEqual(self.install()["changed"], [])

    def test_single_frontend_module_preserves_url_comment_and_backup(self):
        for value in ("/local/community/example-card/card.js", "'/local/kaart.js?v=a,b#fragment'"):
            with self.subTest(value=value):
                source = ("frontend:\r\n  extra_module_url: " + value + "  # mijn kaart\r\n").encode()
                self.config.write_bytes(source)
                result = self.install()
                self.assertEqual((self.root/result["backups"][0]).read_bytes(), source)
                current = self.config.read_bytes()
                self.assertIn(b"  # mijn kaart\r\n", current)
                self.assertNotIn(b"\n", current.replace(b"\r\n", b""))
                node = mc._lookup(current.decode(), ("frontend", "extra_module_url"))[1]
                self.assertIsInstance(node, yaml.SequenceNode)
                self.assertEqual([item.value for item in node.value], [yaml.safe_load(value), mc.MODULE + "?vp_rev=" + mc._module_revision()])
                self.assertEqual(self.install()["changed"], [])

    def test_existing_single_module_keeps_owner_query_and_comment(self):
        line = "  extra_module_url: '" + mc.MODULE + "?v=2' # bewaar"
        self.config.write_text("frontend:\n" + line + "\n")
        self.install()
        current = self.config.read_text()
        self.assertIn("# bewaar", current)
        self.assertIn(mc.MODULE + "?v=2&vp_rev=" + mc._module_revision(), current)
        self.assertEqual(current.count(mc.MODULE), 1)
        self.assertEqual(self.install()["changed"], [])

    def test_update_replaces_only_the_revision_and_preserves_other_urls(self):
        from unittest.mock import patch
        source = 'frontend:\n  extra_module_url: ["/local/unrelated.js", "' + mc.MODULE + '?mode=a,b#info"] # lokaal\n'
        self.config.write_text(source)
        for revision in ("1234", "5678"):
            with patch.object(mc, "_module_revision", return_value=revision):
                self.install()
                current = self.config.read_text()
                self.assertIn(mc.MODULE + "?mode=a,b&vp_rev=" + revision + "#info", current)
                self.assertEqual(current.count("vp_rev="), 1)
                self.assertIn('"/local/unrelated.js"', current)
                self.assertIn("# lokaal", current)
                self.assertEqual(self.install()["changed"], [])

    def test_existing_packages_folder_initially_not_installed(self):
        self.config.write_text("homeassistant:\n  packages: !include_dir_named packages\n")
        plan = mc.prepare_config(self.root)
        (self.root/"packages").mkdir()
        for pkg in mc.PACKAGES:
            (self.root/"packages"/(pkg+".yaml")).write_text("template: []\n")
        mc.apply_config(self.root, plan)
        self.assertEqual(self.config.read_text().count("!include"), 1)

    def test_custom_named_and_merge_named(self):
        for relation in ("!include_dir_named", "!include_dir_merge_named"):
            with self.subTest(relation=relation), tempfile.TemporaryDirectory() as dirname:
                root = Path(dirname)
                folder = root/"mijn indeling"/"pakket"
                nested = folder/"sub"
                nested.mkdir(parents=True)
                existing = nested/"ander.yaml"
                existing.write_text("ander:\n  template: []\n")
                main = root/mc.CONFIG
                main.write_text(f'homeassistant:\n  packages: {relation} "mijn indeling/pakket"\n')
                initial = main.read_text()
                plan = mc.prepare_config(root)
                result = mc.apply_config(root, plan)
                self.assertIn(initial, main.read_text())
                self.assertEqual((root/result["backups"][0]).read_text(), initial)
                self.assertEqual(existing.read_text(), "ander:\n  template: []\n")
                for name in mc.PACKAGES:
                    if relation.endswith("merge_named"):
                        node = mc._mapping(yaml.compose((folder/"vitapower_marketplace.yaml").read_text()),"test")[name][1]
                    else:
                        node = yaml.compose((folder/(name+".yaml")).read_text())
                    self.assertTrue(mc._includes(node, root/"packages"/(name+".yaml"), folder))
                self.assertEqual(mc.apply_config(root, plan)["changed"], [])
                self.assertEqual(mc.prepare_config(root)["changed"], [])

    def test_unchanged_alias_and_existing_module_query(self):
        self.config.write_text("homeassistant:\n  packages:\n    local_alias: !include packages/vitapower_meters.yaml\n"
            "frontend:\n  extra_module_url:\n  - /local/vitapower-plan-card.js?v=2\n")
        self.install()
        after = self.config.read_text()
        self.assertEqual(after.count("packages/vitapower_meters.yaml"), 1)
        self.assertEqual(after.count(mc.MODULE), 1)

    def test_owner_edit_and_name_collisions_preserve_original(self):
        self.config.write_text("default_config:\n")
        plan = mc.prepare_config(self.root)
        original = "# edited by owner\ndefault_config:\n"
        self.config.write_text(original)
        with self.assertRaises(mc.ConfigConflict):
            mc.apply_config(self.root, plan)
        self.assertEqual(self.config.read_text(), original)
        for config in (
            "frontend:\n  extra_module_url: !include kaartjes.yaml\n",
            "homeassistant: !include ha.yaml\n",
            "homeassistant:\n  packages:\n    vitapower_control: !include bestaande.yaml\n",
            "homeassistant:\n  packages: !include_dir_merge_named packages\n",
            "frontend: {}\nfrontend: {}\n",
            "lovelace:\n  dashboards:\n    vitapower-accu:\n      mode: yaml\n      filename: eigen.yaml\n",
            "lovelace: &saved {}\nandere: *saved\n",
            "homeassistant:\n  packages: !include_dir_named ../buiten\n",
        ):
            with self.subTest(config=config):
                self.config.write_text(config)
                with self.assertRaises(mc.ConfigConflict):
                    mc.prepare_config(self.root)
                self.assertEqual(self.config.read_text(), config)

    def test_existing_ui_dashboard_collision(self):
        storage = self.root/".storage"
        storage.mkdir()
        db = storage/"lovelace_dashboards"
        db.write_text(json.dumps({"data":{"items":[{"url_path":mc.SLUG}]}}))
        with self.assertRaisesRegex(mc.ConfigConflict,"gebruikersinterface"):
            mc.prepare_config(self.root,mode="monitor")
        self.assertFalse(self.config.exists())

    def test_concurrent_previews_do_not_duplicate_registrations(self):
        self.config.write_text("default_config:\n")
        plan = mc.prepare_config(self.root)
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = list(pool.map(lambda _: mc.apply_config(self.root, plan), range(2)))
        self.assertEqual(sorted(len(r["changed"]) for r in runs), [0, 1])
        self.assertEqual(self.config.read_text().count("vitapower-accu:"), 1)

    def test_sync_failure_after_config_replacement_retains_required_bundle(self):
        self.config.write_text("default_config:\n")
        def fail_main_sync(path):
            if path == self.root:
                raise OSError("simulated failure")
        with patch.object(mc, "_sync_directory", side_effect=fail_main_sync):
            result = self.install("monitor")
        self.assertIn(mc.DASHBOARD["monitor"], self.config.read_text())
        self.assertTrue(result["warnings"])
        self.assertEqual(self.install("monitor")["changed"], [])

    def test_external_named_package_with_local_alias(self):
        external = self.root/"eigen"
        external.mkdir()
        self.config.write_text("homeassistant:\n  packages: !include_dir_named eigen\n")
        alias = external/"alias.yaml"
        alias.write_text("# handmatig\n!include ../packages/vitapower_meters.yaml\n")
        result = self.install()
        self.assertNotIn("eigen/vitapower_meters.yaml", result["changed"])
        self.assertEqual(self.install()["changed"], [])
        (external/"dubbel.yaml").write_text(alias.read_text())
        with self.assertRaises(mc.ConfigConflict):
            mc.prepare_config(self.root)

    def test_stale_external_include_collision_and_write_failure_rollback(self):
        folder = self.root/"eigen"
        folder.mkdir()
        source = "homeassistant:\n  packages: !include_dir_named eigen\n"
        self.config.write_text(source)
        plan = mc.prepare_config(self.root)
        collision = folder/"vitapower_meters.yaml"
        collision.write_text("sensor: []\n")
        with self.assertRaises(mc.ConfigConflict):
            mc.apply_config(self.root,plan)
        self.assertEqual(collision.read_text(), "sensor: []\n")
        collision.unlink()
        with patch.object(mc.os, "replace", side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                mc.apply_config(self.root,plan)
        self.assertEqual(list(folder.glob("*.yaml")), [])
        self.assertEqual(self.config.read_text(), source)
        self.assertTrue(mc.apply_config(self.root,plan)["changed"])


if __name__ == "__main__":
    unittest.main()

