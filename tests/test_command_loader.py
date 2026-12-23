from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.commands.base import CommandPlugin
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.commands.loader import discover_command_plugins


class TestDiscoverCommandPlugins(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_returns_tuple_of_plugins_and_errors(self) -> None:
        plugins, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        self.assertIsInstance(plugins, list)
        self.assertIsInstance(errors, tuple)

    def test_always_includes_builtin_plugin(self) -> None:
        plugins, _ = discover_command_plugins(self.tmp)
        self.assertTrue(any(isinstance(p, BuiltinCommandPlugin) for p in plugins))

    def test_no_plugins_dir_returns_only_builtins(self) -> None:
        plugins, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        self.assertEqual(errors, ())
        self.assertTrue(all(isinstance(p, CommandPlugin) for p in plugins))

    def test_valid_external_plugin_discovered(self) -> None:
        plugin_dir = self.tmp / "chatbot_plugins"
        plugin_dir.mkdir()
        (plugin_dir / "good_plugin.py").write_text(
            "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
            "MANIFEST = {\n"
            "    'name': 'good_plugin',\n"
            "    'version': '1.0.0',\n"
            "    'description': 'A good plugin',\n"
            "    'author': 'test',\n"
            "    'commands': ['/good_cmd'],\n"
            "    'requires': [],\n"
            "}\n\n"
            "class GoodPlugin(CommandPlugin):\n"
            "    def handle(self, user_input, context):\n"
            "        return CommandResult(handled=False)\n",
            encoding="utf-8",
        )
        plugins, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        plugin_names = [type(p).__name__ for p in plugins]
        self.assertIn("GoodPlugin", plugin_names)

    def test_broken_plugin_returns_error_and_still_has_builtins(self) -> None:
        plugin_dir = self.tmp / "chatbot_plugins"
        plugin_dir.mkdir()
        (plugin_dir / "broken.py").write_text(
            "raise RuntimeError('import crash')\n",
            encoding="utf-8",
        )
        plugins, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        self.assertGreater(len(errors), 0)
        self.assertTrue(any(isinstance(p, BuiltinCommandPlugin) for p in plugins))

    def test_plugin_without_manifest_returns_error(self) -> None:
        plugin_dir = self.tmp / "chatbot_plugins"
        plugin_dir.mkdir()
        (plugin_dir / "no_manifest.py").write_text(
            "x = 1\n",
            encoding="utf-8",
        )
        _, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        self.assertGreater(len(errors), 0)

    def test_explicit_specs_forwarded_and_errors_on_missing_module(self) -> None:
        _, errors = discover_command_plugins(self.tmp, explicit_specs=("nonexistent.module:Plugin",))
        self.assertGreater(len(errors), 0)


if __name__ == "__main__":
    unittest.main()
