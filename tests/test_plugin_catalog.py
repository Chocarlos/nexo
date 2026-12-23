from __future__ import annotations

import hashlib
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.plugin_catalog import discover_plugin_catalog


class PluginCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"plugin-catalog-{uuid4().hex}"
        self.plugin_dir = self.root / "chatbot_plugins"
        self.plugin_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _write_plugin(self, name: str = "ping", *, body: str = "") -> str:
        source = (
            "from pathlib import Path\n"
            "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
            "MANIFEST = {\n"
            f"    'name': {name!r},\n"
            "    'version': '1.0.0',\n"
            "    'description': 'Ping command',\n"
            "    'author': 'tests',\n"
            "    'commands': ['/ping'],\n"
            "    'requires': [],\n"
            "}\n\n"
            f"{body}\n"
            "class PingPlugin(CommandPlugin):\n"
            "    def handle(self, user_input, context):\n"
            "        return CommandResult(handled=False)\n"
        )
        (self.plugin_dir / "ping.py").write_text(source, encoding="utf-8")
        return source

    def test_discovers_workspace_plugin_without_executing_top_level(self) -> None:
        sentinel = self.root / "sentinel.txt"
        self._write_plugin(body=f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')")

        catalog = discover_plugin_catalog(self.root, workspace_plugins_enabled=False)

        self.assertEqual(catalog["summary"]["total"], 1)
        self.assertFalse(sentinel.exists())
        entry = catalog["entries"][0]
        self.assertEqual(entry["name"], "ping")
        self.assertEqual(entry["commands"], ["/ping"])
        self.assertEqual(entry["status"], "discovered_disabled")
        self.assertFalse(entry["load_enabled"])
        self.assertEqual(entry["path"], "chatbot_plugins/ping.py")

    def test_enabled_workspace_plugins_are_marked_load_enabled(self) -> None:
        self._write_plugin()

        catalog = discover_plugin_catalog(self.root, workspace_plugins_enabled=True)

        entry = catalog["entries"][0]
        self.assertEqual(entry["status"], "load_enabled")
        self.assertTrue(entry["load_enabled"])
        self.assertEqual(catalog["summary"]["load_enabled"], 1)

    def test_invalid_manifest_is_listed_without_crash(self) -> None:
        (self.plugin_dir / "bad.py").write_text(
            "MANIFEST = {'name': '', 'version': '1.0.0', 'description': 'x', 'author': 'tests', 'commands': ['/bad']}\n",
            encoding="utf-8",
        )

        catalog = discover_plugin_catalog(self.root, workspace_plugins_enabled=True)

        self.assertEqual(catalog["entries"][0]["status"], "invalid")
        self.assertIn("MANIFEST", catalog["entries"][0]["reason"])
        self.assertEqual(catalog["summary"]["invalid"], 1)

    def test_allowlist_marks_unlisted_digest_as_quarantined(self) -> None:
        self._write_plugin()

        catalog = discover_plugin_catalog(self.root, workspace_plugins_enabled=True)

        entry = catalog["entries"][0]
        self.assertEqual(entry["status"], "load_enabled")

        import os

        previous = os.environ.get("NEXO_PLUGIN_ALLOWLIST")
        os.environ["NEXO_PLUGIN_ALLOWLIST"] = "deadbeef"
        try:
            quarantined = discover_plugin_catalog(self.root, workspace_plugins_enabled=True)
        finally:
            if previous is None:
                os.environ.pop("NEXO_PLUGIN_ALLOWLIST", None)
            else:
                os.environ["NEXO_PLUGIN_ALLOWLIST"] = previous

        self.assertEqual(quarantined["entries"][0]["status"], "quarantined_by_allowlist")
        self.assertFalse(quarantined["entries"][0]["load_enabled"])
        self.assertEqual(quarantined["summary"]["quarantined"], 1)

    def test_configured_spec_is_discovered(self) -> None:
        source = self._write_plugin()
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()

        catalog = discover_plugin_catalog(
            self.root,
            explicit_specs=("chatbot_plugins.ping:PingPlugin",),
            workspace_plugins_enabled=False,
        )

        configured = [entry for entry in catalog["entries"] if entry["source"] == "configured"]
        self.assertEqual(len(configured), 1)
        self.assertEqual(configured[0]["digest_sha256"], digest)
        self.assertTrue(configured[0]["load_enabled"])


if __name__ == "__main__":
    unittest.main()
