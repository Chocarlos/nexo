"""Contrato del registro independiente de app.py."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.terminal.screens import registry
from nexo.terminal.screens.base import TerminalSection


class _HomePlaceholder(TerminalSection):
    section_id = "home"
    title = "Inicio"
    navigation_number = 1
    placeholder = True


class RegistryTests(unittest.TestCase):
    def test_module_discovered_without_app_edit(self):
        from nexo.terminal import screens

        registry.registered_sections()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(registry._SECTIONS, {"home": _HomePlaceholder}),
        ):
            Path(directory, "example_s4.py").write_text(
                "from nexo.terminal.screens.base import TerminalSection\n"
                "from nexo.terminal.screens.registry import registrar_pantalla\n"
                "@registrar_pantalla\n"
                "class Example(TerminalSection):\n"
                '    section_id = "home"\n'
                '    title = "Ejemplo"\n'
                "    navigation_number = 1\n",
                encoding="utf-8",
            )
            try:
                with patch.object(screens, "__path__", [*screens.__path__, directory]):
                    self.assertEqual(registry.registered_sections()[0].title, "Ejemplo")
            finally:
                sys.modules.pop("nexo.terminal.screens.example_s4", None)

    def test_nine_sections_and_replacement(self):
        sections = registry.registered_sections()
        self.assertEqual([item.navigation_number for item in sections], list(range(1, 10)))
        with patch.dict(registry._SECTIONS, {"home": _HomePlaceholder}):

            @registry.registrar_pantalla
            class Example(TerminalSection):
                section_id = "home"
                title = "Ejemplo"
                navigation_number = 1

            self.assertIs(registry.registered_sections()[0], Example)
            with self.assertRaises(ValueError):

                @registry.registrar_pantalla
                class Duplicate(Example):
                    pass

    def test_invalid_number_rejected(self):
        with self.assertRaises(ValueError):

            @registry.registrar_pantalla
            class Invalid(TerminalSection):
                section_id = "invalid"
                title = "Invalid"
                navigation_number = 10
