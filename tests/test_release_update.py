"""Regressions for HACS review. No standalone updater or package installation."""
import ast
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/vitapower_setup"


class ReleaseOwnership(unittest.TestCase):
    def test_no_background_updates(self):
        for name in ("update.py", "release_update.py", "release_files.py", "switch.py",
                     "statistics_resource.py", "marketplace_bundle.py", "bundle.zip"):
            self.assertFalse((COMPONENT / name).exists(), name)
        for path in COMPONENT.rglob("*.py"):
            code = path.read_text(encoding="utf8")
            for value in ("async_install_repository", "async_update_entity(", "update.install",
                          "github.com/repos/", "ReleaseUpdater(", "async_set_disabled_by("):
                self.assertNotIn(value, code, path)
            for node in ast.walk(ast.parse(code)):
                if not isinstance(node, ast.Call):
                    continue
                call = ast.unparse(node.func)
                if call.endswith(".services.async_call"):
                    self.assertFalse(any(a.value in {"restart","install","update","reload_all"}
                        for a in node.args if isinstance(a,ast.Constant)),path)
                self.assertNotIn(call.split(".")[-1], {"write_bytes","write_text","unlink","rename",
                    "rmtree","extractall","copyfile","move","mkdir","makedirs","symlink_to"}, path)
                self.assertFalse(call.endswith(".states.async_set"), path)

    def test_card_never_installs_dependencies(self):
        js = (COMPONENT/"www/vitapower-plan-card.js").read_text(encoding="utf8")
        for fragment in ("marketplace/repository/install", "hacs/repository/install",
                         "async_install_repository", "update.install", "/local/vitapower-"):
            self.assertNotIn(fragment,js)
        readme = (ROOT/"README.md").read_text(encoding="utf8")
        self.assertIn("https://github.com/cataseven/Statistics-Graph-Chart-Card", readme)
        self.assertIn("Statistics Graph Chart Card", readme)

    def test_updates_use_the_same_public_hacs_asset(self):
        workflow = (ROOT / ".github/workflows/controle.yml").read_text(encoding="utf8")
        self.assertIn('gh release create "$tag" "$asset" "$manual"', workflow)
        self.assertIn('tag="v$version"', workflow)
        self.assertIn('echo "version=$tag"', workflow)
        self.assertIn('gh release view "$tag"', workflow)
        self.assertNotIn('gh release create "$version"', workflow)
        self.assertIn("vitapower_setup.zip", workflow)
        self.assertIn("Home-Assistant-installatie.zip", workflow)
        self.assertIn("needs: [controle, hacs, hassfest]", workflow)
        self.assertIn("sha256sum --check", workflow)
        version = json.loads((COMPONENT/"manifest.json").read_bytes())["version"]
        self.assertIn(f"/releases/download/v{version}/Home-Assistant-installatie.zip",
                      (COMPONENT/"config_flow.py").read_text(encoding="utf8"))

    def test_optional_ha_imports_are_declared(self):
        manifest = json.loads((COMPONENT/"manifest.json").read_bytes())
        self.assertTrue({"hassio", "recorder"} <= set(manifest["after_dependencies"]))
        self.assertTrue({"frontend", "http", "modbus"} <= set(manifest["dependencies"]))
        self.assertNotIn("hassio", manifest["dependencies"])
