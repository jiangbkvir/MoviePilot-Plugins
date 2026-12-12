import ast
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "package.v3.json"


def version_key(value):
    return tuple(int(part) for part in value.lstrip("v").split("."))


def plugin_version_from_source(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if not isinstance(item, ast.Assign):
                continue
            for target in item.targets:
                if isinstance(target, ast.Name) and target.id == "plugin_version":
                    return ast.literal_eval(item.value)
    return None


class ManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_only_v3_layout_exists(self):
        self.assertFalse((ROOT / "package.v2.json").exists())
        self.assertFalse((ROOT / "package.json").exists())
        self.assertFalse((ROOT / "plugins.v2").exists())
        self.assertFalse((ROOT / "plugins").exists())
        self.assertTrue((ROOT / "plugins.v3").is_dir())

    def test_manifest_matches_plugin_sources(self):
        self.assertEqual(
            {
                "ForumRssMonitor",
                "GGPTMedalBuyer",
                "PlayletLottery",
                "ScriptRunner",
                "TangLottery",
                "UnCrossSeedChecker",
            },
            set(self.manifest)
        )
        for plugin_id, meta in self.manifest.items():
            plugin_dir = ROOT / "plugins.v3" / plugin_id.lower()
            source = plugin_dir / "__init__.py"
            self.assertTrue(source.is_file(), plugin_id)
            self.assertTrue((plugin_dir / "README.md").is_file(), plugin_id)
            self.assertEqual(meta["version"], plugin_version_from_source(source), plugin_id)
            self.assertEqual(">=3.0.0", meta["system_version"], plugin_id)
            self.assertEqual(1, meta["level"], plugin_id)

    def test_history_is_current_and_sorted(self):
        for plugin_id, meta in self.manifest.items():
            versions = list(meta["history"])
            self.assertEqual(f"v{meta['version']}", versions[0], plugin_id)
            self.assertEqual(
                sorted(versions, key=version_key, reverse=True),
                versions,
                plugin_id
            )
            for version in versions:
                self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
                self.assertTrue(meta["history"][version].strip(), plugin_id)

    def test_plugin_versions_use_v3_major(self):
        for plugin_id, meta in self.manifest.items():
            self.assertTrue(meta["version"].startswith("3."), plugin_id)
            self.assertGreaterEqual(version_key(meta["version"]), (3, 0, 0), plugin_id)

    def test_old_imports_are_absent(self):
        forbidden = re.compile(
            r"(app\.core|app\.helper|app\.utils|app\.db\.site_oper|"
            r"app\.log\b|app\.plugins\b|register_plugin_api)"
        )
        for source in (ROOT / "plugins.v3").glob("*/__init__.py"):
            text = source.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), source)

    def test_plugin_api_paths_are_relative(self):
        pattern = re.compile(r'"path"\s*:\s*"([^"]+)"')
        for source in (ROOT / "plugins.v3").glob("*/__init__.py"):
            for path in pattern.findall(source.read_text(encoding="utf-8")):
                self.assertTrue(path.startswith("/"), source)
                self.assertFalse(path.startswith("/api/"), source)
                if source.parent.name != path.strip("/").split("/")[0].lower():
                    self.assertNotIn(
                        source.parent.name,
                        path.strip("/").lower(),
                        f"{source}: API 路径不应重复插件 ID"
                    )


if __name__ == "__main__":
    unittest.main()
