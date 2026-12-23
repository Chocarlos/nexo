"""Fase C1: logica agnostica de UI de la cara terminal unificada.

Verifica deteccion de Textual, delegacion al arranque y el mensaje con el reemplazo cuando no hay Textual o TTY (la TUI clasica
de paneles se retiro). No requiere Textual instalado.
"""

from __future__ import annotations

import contextlib
import io
import unittest
from unittest.mock import patch

from nexo import terminal_face


class TextualDetectionTests(unittest.TestCase):
    def test_returns_bool(self) -> None:
        self.assertIsInstance(terminal_face.textual_available(), bool)


class RunTerminalFaceTests(unittest.TestCase):
    def test_sin_textual_no_hay_interfaz_y_explica_el_reemplazo(self) -> None:
        # B4 (NEXO-7d6.11): la TUI clasica de paneles se retiro; sin Textual se explica que
        # instalar y se sale con 2 SIN construir el engine.
        stderr = io.StringIO()
        with (
            patch.object(terminal_face, "textual_available", return_value=False),
            contextlib.redirect_stderr(stderr),
        ):
            rc = terminal_face.run_terminal_face()
        self.assertEqual(rc, 2)
        self.assertIn("nexo[tui]", stderr.getvalue())
        self.assertIn("nexo exec", stderr.getvalue())

    def test_launches_textual_when_available_and_tty(self) -> None:
        with (
            patch.object(terminal_face, "textual_available", return_value=True),
            patch("sys.stdout.isatty", return_value=True),
            patch("sys.stdin.isatty", return_value=True),
            patch("nexo.terminal_face.run_textual_face", return_value=0) as fake,
        ):
            rc = terminal_face.run_terminal_face()
        fake.assert_called_once_with()
        self.assertEqual(rc, 0)

    def test_sin_tty_no_hay_interfaz_y_explica_el_reemplazo(self) -> None:
        stderr = io.StringIO()
        with (
            patch.object(terminal_face, "textual_available", return_value=True),
            patch("sys.stdout.isatty", return_value=False),
            patch("sys.stdin.isatty", return_value=True),
            patch("nexo.terminal_face.run_textual_face", return_value=0) as fake,
            contextlib.redirect_stderr(stderr),
        ):
            rc = terminal_face.run_terminal_face()
        self.assertEqual(rc, 2)
        fake.assert_not_called()
        self.assertIn("terminal interactiva", stderr.getvalue())
        self.assertIn("nexo exec", stderr.getvalue())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
