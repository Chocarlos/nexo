from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path


class TestCommandsPackageImports(unittest.TestCase):
    """Verifica que nexo.commands expone correctamente su API pública."""

    def test_package_is_importable(self) -> None:
        import nexo.commands as commands_pkg

        self.assertIsInstance(commands_pkg, types.ModuleType)

    def test_command_context_importable(self) -> None:
        from nexo.commands import CommandContext

        self.assertIsNotNone(CommandContext)

    def test_command_plugin_importable(self) -> None:
        from nexo.commands import CommandPlugin

        self.assertIsNotNone(CommandPlugin)

    def test_command_result_importable(self) -> None:
        from nexo.commands import CommandResult

        self.assertIsNotNone(CommandResult)

    def test_builtin_command_plugin_importable(self) -> None:
        from nexo.commands import BuiltinCommandPlugin

        self.assertIsNotNone(BuiltinCommandPlugin)

    def test_local_command_handler_importable(self) -> None:
        from nexo.commands import LocalCommandHandler

        self.assertIsNotNone(LocalCommandHandler)

    def test_discover_command_plugins_importable(self) -> None:
        from nexo.commands import discover_command_plugins

        self.assertTrue(callable(discover_command_plugins))

    def test_all_dunder_contains_expected_names(self) -> None:
        import nexo.commands as commands_pkg

        expected = {
            "BuiltinCommandPlugin",
            "CommandContext",
            "CommandPlugin",
            "CommandResult",
            "LocalCommandHandler",
            "discover_command_plugins",
        }
        self.assertEqual(set(commands_pkg.__all__), expected)

    def test_all_exported_names_are_accessible_as_attributes(self) -> None:
        import nexo.commands as commands_pkg

        for name in commands_pkg.__all__:
            with self.subTest(name=name):
                self.assertTrue(hasattr(commands_pkg, name), f"Falta atributo: {name}")

    def test_package_in_sys_modules_after_import(self) -> None:
        import nexo.commands  # noqa: F401

        self.assertIn("nexo.commands", sys.modules)

    def test_importlib_import_works(self) -> None:
        mod = importlib.import_module("nexo.commands")
        self.assertIsNotNone(mod)


class TestCommandsPackageTypes(unittest.TestCase):
    """Verifica que los tipos exportados tienen la estructura correcta."""

    def test_command_plugin_is_class(self) -> None:
        from nexo.commands import CommandPlugin

        self.assertTrue(isinstance(CommandPlugin, type))

    def test_command_context_is_dataclass(self) -> None:
        import dataclasses

        from nexo.commands import CommandContext

        self.assertTrue(dataclasses.is_dataclass(CommandContext))

    def test_command_result_is_dataclass(self) -> None:
        import dataclasses

        from nexo.commands import CommandResult

        self.assertTrue(dataclasses.is_dataclass(CommandResult))

    def test_builtin_plugin_is_subclass_of_command_plugin(self) -> None:
        from nexo.commands import BuiltinCommandPlugin, CommandPlugin

        self.assertTrue(issubclass(BuiltinCommandPlugin, CommandPlugin))

    def test_command_result_defaults_to_not_handled(self) -> None:
        from nexo.commands import CommandResult

        result = CommandResult(handled=False)
        self.assertFalse(result.handled)

    def test_command_result_can_be_handled(self) -> None:
        from nexo.commands import CommandResult

        result = CommandResult(handled=True, user_message="OK")
        self.assertTrue(result.handled)
        self.assertEqual(result.user_message, "OK")

    def test_command_plugin_handle_raises_not_implemented(self) -> None:
        from nexo.commands import CommandPlugin

        plugin = CommandPlugin()
        with self.assertRaises(NotImplementedError):
            plugin.handle("test", None)  # type: ignore[arg-type]


class TestDiscoverCommandPluginsViaPackage(unittest.TestCase):
    """Verifica que discover_command_plugins funciona al importarse desde nexo.commands."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_returns_plugins_list_and_errors_tuple(self) -> None:
        from nexo.commands import discover_command_plugins

        plugins, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        self.assertIsInstance(plugins, list)
        self.assertIsInstance(errors, tuple)

    def test_builtin_plugin_always_present(self) -> None:
        from nexo.commands import BuiltinCommandPlugin, discover_command_plugins

        plugins, _ = discover_command_plugins(self.tmp)
        self.assertTrue(any(isinstance(p, BuiltinCommandPlugin) for p in plugins))

    def test_empty_workspace_yields_no_errors(self) -> None:
        from nexo.commands import discover_command_plugins

        _, errors = discover_command_plugins(self.tmp)
        self.assertEqual(errors, ())

    def test_explicit_invalid_spec_yields_error(self) -> None:
        from nexo.commands import discover_command_plugins

        _, errors = discover_command_plugins(self.tmp, explicit_specs=("no.such.module:Plugin",))
        self.assertGreater(len(errors), 0)

    def test_valid_plugin_file_discovered_via_package(self) -> None:
        from nexo.commands import discover_command_plugins

        plugin_dir = self.tmp / "chatbot_plugins"
        plugin_dir.mkdir()
        (plugin_dir / "via_pkg.py").write_text(
            "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
            "MANIFEST = {\n"
            "    'name': 'via_pkg',\n"
            "    'version': '1.0.0',\n"
            "    'description': 'Plugin cargado via nexo.commands',\n"
            "    'author': 'test',\n"
            "    'commands': ['/via_pkg'],\n"
            "    'requires': [],\n"
            "}\n\n"
            "class ViaPkgPlugin(CommandPlugin):\n"
            "    def handle(self, user_input, context):\n"
            "        return CommandResult(handled=False)\n",
            encoding="utf-8",
        )
        plugins, errors = discover_command_plugins(self.tmp, load_workspace_plugins=True)
        self.assertFalse(errors)
        self.assertTrue(any(type(p).__name__ == "ViaPkgPlugin" for p in plugins))


if __name__ == "__main__":
    unittest.main()
