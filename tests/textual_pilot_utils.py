"""Base comun de las pruebas Pilot de la cara Textual.

``unittest.IsolatedAsyncioTestCase`` ejecuta cada prueba con el modo debug de
asyncio activo. Con Textual ese modo encarece cada ciclo del bucle: medido el
04-11-2026, una prueba trivial pasa de 0,44 s a 3,6 s, y era la mayor parte de
los ~7 min de ``tests/test_terminal_face_app.py`` (97 pruebas a ~5 s cada una).

``PilotTestCase`` apaga ese modo por defecto. ``NEXO_TEST_ASYNCIO_DEBUG=1`` lo
vuelve a encender para cazar corrutinas sin ``await``, callbacks lentos o
recursos sin cerrar.
"""

from __future__ import annotations

import asyncio
import os
import unittest
from typing import Any

from tests.py310_compat import enter_context

ASYNCIO_DEBUG_ENV = "NEXO_TEST_ASYNCIO_DEBUG"


def asyncio_debug_requested(env: dict[str, str] | None = None) -> bool:
    """True si ``NEXO_TEST_ASYNCIO_DEBUG`` pide el modo debug de asyncio."""
    source = os.environ if env is None else env
    return source.get(ASYNCIO_DEBUG_ENV, "").strip().lower() in {"1", "true", "yes", "si"}


class PilotTestCase(unittest.IsolatedAsyncioTestCase):
    """``IsolatedAsyncioTestCase`` con el modo debug de asyncio bajo control explicito."""

    if not hasattr(unittest.IsolatedAsyncioTestCase, "enterContext"):
        enterContext = enter_context

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        asyncio.get_running_loop().set_debug(asyncio_debug_requested())


def chat_texts(app: Any) -> list[str]:
    """Texto fuente en el orden del transcript; no depende de Rich Group."""
    from nexo.terminal.widgets.markdown_message import MarkdownMessage

    return [
        widget.text if isinstance(widget, MarkdownMessage) else str(widget.renderable)
        for widget in app.query("ChatMessage, MarkdownMessage")
    ]
