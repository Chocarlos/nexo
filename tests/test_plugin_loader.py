from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.plugin_loader import PluginLoader


class PluginLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"plugins-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot_plugins").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_valid_plugin_manifest_loads(self) -> None:
        (self.root / "chatbot_plugins" / "ping.py").write_text(
            (
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'ping',\n"
                "    'version': '1.0.0',\n"
                "    'description': 'Ping command',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/ping'],\n"
                "    'requires': [],\n"
                "}\n\n"
                "class PingPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertFalse(result.errors)
        self.assertTrue(any(plugin.__class__.__name__ == "PingPlugin" for plugin in result.plugins))

    def _write_ping_plugin(self) -> str:
        source = (
            "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
            "MANIFEST = {\n"
            "    'name': 'ping',\n"
            "    'version': '1.0.0',\n"
            "    'description': 'Ping command',\n"
            "    'author': 'tests',\n"
            "    'commands': ['/ping'],\n"
            "    'requires': [],\n"
            "}\n\n"
            "class PingPlugin(CommandPlugin):\n"
            "    def handle(self, user_input, context):\n"
            "        return CommandResult(handled=False)\n"
        )
        (self.root / "chatbot_plugins" / "ping.py").write_text(source, encoding="utf-8")
        return source

    def test_allowlist_quarantines_plugin_with_unlisted_digest(self) -> None:
        # NEXO-AUDIT-022: con allowlist activa, un plugin cuyo digest no este listado
        # queda en cuarentena y NO se ejecuta (no se hace exec del codigo).
        self._write_ping_plugin()

        result = PluginLoader(self.root, load_workspace_plugins=True, allowlist=frozenset({"deadbeef"})).load()

        self.assertFalse(any(plugin.__class__.__name__ == "PingPlugin" for plugin in result.plugins))
        self.assertTrue(any("ping.py" in entry for entry in result.quarantined))

    def test_allowlist_allows_plugin_with_listed_digest(self) -> None:
        # NEXO-AUDIT-022: el plugin se ejecuta solo si su digest sha256 esta en la allowlist.
        import hashlib

        source = self._write_ping_plugin()
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()

        result = PluginLoader(self.root, load_workspace_plugins=True, allowlist=frozenset({digest})).load()

        self.assertFalse(result.errors)
        self.assertTrue(any(plugin.__class__.__name__ == "PingPlugin" for plugin in result.plugins))

    def test_workspace_plugins_are_not_autoloaded_without_opt_in(self) -> None:
        sentinel = self.root / "sentinel_autoload.txt"
        (self.root / "chatbot_plugins" / "ping.py").write_text(
            (
                "from pathlib import Path\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'ping',\n"
                "    'version': '1.0.0',\n"
                "    'description': 'Ping command',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/ping'],\n"
                "    'requires': [],\n"
                "}\n\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "class PingPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root).load()

        self.assertFalse(result.errors)
        self.assertFalse(sentinel.exists())
        self.assertFalse(any(plugin.__class__.__name__ == "PingPlugin" for plugin in result.plugins))

    def test_missing_manifest_is_rejected_without_crash(self) -> None:
        (self.root / "chatbot_plugins" / "missing.py").write_text(
            (
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "class MissingManifestPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertTrue(result.quarantined)
        self.assertIn("no define MANIFEST", result.errors[0])
        self.assertFalse(any(plugin.__class__.__name__ == "MissingManifestPlugin" for plugin in result.plugins))

    def test_empty_name_manifest_is_rejected(self) -> None:
        (self.root / "chatbot_plugins" / "bad.py").write_text(
            (
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': '',\n"
                "    'version': '1.0.0',\n"
                "    'description': 'Bad command',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/bad'],\n"
                "    'requires': [],\n"
                "}\n\n"
                "class BadPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertIn("MANIFEST", result.errors[0])

    def test_plugin_with_builtin_command_collision_is_rejected(self) -> None:
        (self.root / "chatbot_plugins" / "collision.py").write_text(
            (
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'collision',\n"
                "    'version': '1.0.0',\n"
                "    'description': 'Bad command',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/status'],\n"
                "    'requires': [],\n"
                "}\n\n"
                "class CollisionPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertTrue(result.quarantined)
        self.assertIn("reservados", result.errors[0])
        self.assertFalse(any(plugin.__class__.__name__ == "CollisionPlugin" for plugin in result.plugins))

    def test_quarantined_plugin_is_not_reloaded_in_same_session(self) -> None:
        bad = self.root / "chatbot_plugins" / "bad_import.py"
        bad.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
        loader = PluginLoader(self.root, load_workspace_plugins=True)

        first = loader.load()
        second = loader.load()

        self.assertTrue(first.quarantined)
        self.assertIn("Plugin en cuarentena omitido", second.errors[0])

    def test_missing_manifest_does_not_execute_top_level(self) -> None:
        sentinel = self.root / "sentinel_missing.txt"
        (self.root / "chatbot_plugins" / "missing_exec.py").write_text(
            (
                "from pathlib import Path\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "class MissingManifestPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_malformed_manifest_does_not_execute_top_level(self) -> None:
        sentinel = self.root / "sentinel_malformed.txt"
        (self.root / "chatbot_plugins" / "dynamic_manifest.py").write_text(
            (
                "from pathlib import Path\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "def build_manifest():\n"
                "    return {'name': 'x'}\n\n"
                "MANIFEST = build_manifest()\n\n"
                "class DynamicManifestPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_incompatible_api_version_rejected_before_import(self) -> None:
        sentinel = self.root / "sentinel_api.txt"
        (self.root / "chatbot_plugins" / "bad_api.py").write_text(
            (
                "from pathlib import Path\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'bad_api',\n"
                "    'version': '1.0.0',\n"
                "    'api_version': '999',\n"
                "    'description': 'Bad api',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/bad_api'],\n"
                "    'requires': [],\n"
                "}\n\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "class BadApiPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_invalid_entry_point_rejected_before_import(self) -> None:
        sentinel = self.root / "sentinel_entry.txt"
        (self.root / "chatbot_plugins" / "bad_entry.py").write_text(
            (
                "from pathlib import Path\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'bad_entry',\n"
                "    'version': '1.0.0',\n"
                "    'api_version': '1',\n"
                "    'entry_point': '../Bad',\n"
                "    'description': 'Bad entry',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/bad_entry'],\n"
                "    'requires': [],\n"
                "}\n\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "class BadEntryPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, load_workspace_plugins=True).load()

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_explicit_path_traversal_rejected_without_import(self) -> None:
        outside = self.root.parent / f"outside_plugin_{uuid4().hex}.py"
        sentinel = self.root / "sentinel_traversal.txt"
        outside.write_text(
            (
                "from pathlib import Path\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "MANIFEST = {'name': 'outside', 'version': '1.0.0', 'description': 'x', 'author': 'tests', 'commands': ['/outside']}\n"
            ),
            encoding="utf-8",
        )
        try:
            rel = outside.relative_to(self.root)
        except ValueError:
            rel = Path("..") / outside.name
        try:
            result = PluginLoader(self.root, explicit_specs=(f"{rel}:OutsidePlugin",)).load()
        finally:
            outside.unlink(missing_ok=True)

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_symlink_outside_plugin_dir_rejected_without_import(self) -> None:
        outside = self.root.parent / f"linked_plugin_{uuid4().hex}.py"
        sentinel = self.root / "sentinel_symlink.txt"
        outside.write_text(
            (
                "from pathlib import Path\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {'name': 'linked', 'version': '1.0.0', 'description': 'x', 'author': 'tests', 'commands': ['/linked']}\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "class LinkedPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )
        link = self.root / "chatbot_plugins" / "linked.py"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            outside.unlink(missing_ok=True)
            self.skipTest(f"symlink no disponible: {exc}")
        try:
            result = PluginLoader(self.root, load_workspace_plugins=True).load()
        finally:
            outside.unlink(missing_ok=True)

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_package_init_is_not_imported_for_manifest_discovery(self) -> None:
        package_dir = self.root / "chatbot_plugins" / "pkg"
        package_dir.mkdir()
        sentinel = self.root / "sentinel_pkg_init.txt"
        (package_dir / "__init__.py").write_text(
            (
                "from pathlib import Path\n"
                f"Path({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
                "MANIFEST = {'name': 'pkg', 'version': '1.0.0', 'description': 'x', 'author': 'tests', 'commands': ['/pkg']}\n"
            ),
            encoding="utf-8",
        )

        result = PluginLoader(self.root, explicit_specs=("chatbot_plugins.pkg.__init__:PkgPlugin",)).load()

        self.assertTrue(result.errors)
        self.assertFalse(sentinel.exists())

    def test_valid_plugin_imports_top_level_once_per_digest(self) -> None:
        counter = self.root / "counter.txt"
        (self.root / "chatbot_plugins" / "counted.py").write_text(
            (
                "from pathlib import Path\n"
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {\n"
                "    'name': 'counted',\n"
                "    'version': '1.0.0',\n"
                "    'api_version': '1',\n"
                "    'entry_point': 'CountedPlugin',\n"
                "    'description': 'Counted command',\n"
                "    'author': 'tests',\n"
                "    'commands': ['/counted'],\n"
                "    'requires': [],\n"
                "}\n\n"
                f"_counter = Path({str(counter)!r})\n"
                "_counter.write_text(str(int(_counter.read_text(encoding='utf-8') or '0') + 1) if _counter.exists() else '1', encoding='utf-8')\n"
                "class CountedPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )
        loader = PluginLoader(self.root, load_workspace_plugins=True)

        first = loader.load()
        second = loader.load()

        self.assertFalse(first.errors)
        self.assertFalse(second.errors)
        self.assertEqual(counter.read_text(encoding="utf-8"), "1")

    def test_clean_process_can_import_plugin_loader_directly(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", "from nexo.plugin_loader import PluginLoader; print(PluginLoader.__name__)"],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PluginLoader", result.stdout)


if __name__ == "__main__":
    unittest.main()
