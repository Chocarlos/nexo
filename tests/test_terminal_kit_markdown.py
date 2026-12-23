"""Pruebas Pilot del MarkdownMessage del kit F2/F3 (tui-preview-spec).

Markdown seguro (sin markup de Rich/Textual, enlaces sin abrir), tolerante
al streaming, en 120x36 + barrido 80x24/60x20, y sonda AA sobre estilos
resueltos con ``measure()`` de ``tests/terminal_contrast_utils.py`` en ambos
temas (proceso aparte por tema).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from rich.console import Group
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual.app import App
from textual.geometry import Region

from nexo.terminal.theme.styles import APP_CSS
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_DOCUMENTO = """# Titulo

Parrafo con **negrita**, *italica*, `codigo`, [enlace](http://ejemplo) y [corchetes] literales.

- uno
- dos
  - anidado

1. primero
2. segundo

| a | b |
|---|---|
| 1 | 2 |

```python
x = 1
```

> cita

---

final"""


async def _wait_until(pilot: Any, predicate: Callable[[], Any], *, timeout: float = 10.0) -> None:
    """Espera (con plazo) a que ``predicate()`` sea verdadero (patron de tests/test_terminal_face_app.py)."""
    deadline = time.monotonic() + timeout
    await pilot.pause(0.02)
    while True:
        try:
            if predicate():
                return
        except Exception:  # noqa: BLE001 - el widget puede no estar listo aun
            pass
        if time.monotonic() >= deadline:
            raise AssertionError("La condicion observable de la UI no llego antes del plazo")
        await pilot.pause(0.02)


def _rendered_text(widget: Any) -> str:
    """Texto plano visible del widget (por sus strips renderizados)."""
    region = Region(0, 0, widget.size.width, max(widget.size.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


def _blocks(widget: MarkdownMessage) -> list[Any]:
    """Bloques renderizados (el Group interno que se pasa a Static)."""
    content = widget._content  # noqa: SLF001 - el kit expone su contenido via Static
    return list(content.renderables) if isinstance(content, Group) else [content]


class _MarkdownApp(App[None]):
    """App minima del kit: SOLO el mensaje markdown con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, text: str = _DOCUMENTO) -> None:
        super().__init__()
        self._text = text

    def compose(self) -> Any:
        yield MarkdownMessage(self._text, id="md")


class MarkdownBehavior(PilotTestCase):
    async def test_controles_terminales_son_literales_en_prosa_y_codigo(self) -> None:
        enlace_osc = "modelo\x1b]8;;https://example.invalid\x1b\\enlace\x1b]8;;\x1b\\"
        app = _MarkdownApp(enlace_osc + "\n\n```\ncontrol\u009b2J\n```")
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: "control" in _rendered_text(mensaje))
            rendered = _rendered_text(mensaje)
            self.assertIn(r"modelo\x1b]8;;", rendered)
            self.assertIn(r"control\x9b2J", rendered)
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\u009b", rendered)

    async def test_render_sin_markup_y_enlaces_como_texto(self) -> None:
        app = _MarkdownApp()
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: mensaje.size.height > 4)
            rendered = _rendered_text(mensaje)
            self.assertIn("negrita", rendered)
            self.assertNotIn("**", rendered)
            self.assertIn("[corchetes]", rendered)  # sin interpretar: tal cual
            self.assertIn("enlace", rendered)
            self.assertNotIn("http://ejemplo", rendered)  # sin URL ni apertura
            self.assertIn("codigo", rendered)

    async def test_html_crudo_y_markup_rich_son_inertes(self) -> None:
        """El texto del modelo NO es de confianza: nada se interpreta ni abre."""
        app = _MarkdownApp("")
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: mensaje.size.height >= 1)
            hostil = "\n".join(
                [
                    "markup [red]rojo[/red] y [link=http://x]enlace[/link] de Rich",
                    "html <b>negrita</b> y <script>alert(1)</script> crudo",
                    "<div class='x'>bloque crudo</div>",
                    "![alt seguro](http://x/y.png)",
                    "[pinchazo](javascript:alert(1))",
                ]
            )
            mensaje.update_text(hostil)
            await _wait_until(pilot, lambda: "[red]rojo[/red]" in _rendered_text(mensaje))
            rendered = _rendered_text(mensaje)
            # Markup de Rich y HTML se ven tal cual: jamas se interpretan.
            self.assertIn("[red]rojo[/red]", rendered)
            self.assertIn("[link=http://x]enlace[/link]", rendered)
            self.assertIn("<b>negrita</b>", rendered)
            self.assertIn("<script>alert(1)</script>", rendered)
            self.assertIn("<div class='x'>bloque crudo</div>", rendered)
            # Imagen valida: solo se pinta el alt, la URL no aparece.
            self.assertIn("alt seguro", rendered)
            self.assertNotIn("http://x/y.png", rendered)
            # Enlace javascript: markdown-it lo rechaza y queda TODO literal;
            # ningun segmento con estilo de enlace (subrayado) lo cubre, y el
            # widget no define ninguna accion de apertura (solo texto pintado).
            self.assertIn("[pinchazo](javascript:alert(1))", rendered)
            for block in _blocks(mensaje):
                if isinstance(block, Text):
                    for span in block.spans:
                        if "underline" in str(span.style):
                            self.assertNotIn("javascript", block.plain[span.start : span.end], block.plain)
            await pilot.click(MarkdownMessage)
            await pilot.pause()
            self.assertEqual(mensaje.text, hostil)

    async def test_encabezado_negrita_y_estilos_inline(self) -> None:
        app = _MarkdownApp()
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: mensaje.size.height > 4)
            texts = [block for block in _blocks(mensaje) if isinstance(block, Text)]
            plain = "\n".join(text.plain for text in texts)
            self.assertIn("Titulo", plain)
            for text in texts:
                if "Titulo" in text.plain:
                    self.assertTrue(any("bold" in str(span.style) for span in text.spans))
                if "enlace" in text.plain:
                    self.assertTrue(any("underline" in str(span.style) for span in text.spans))
                if "codigo" in text.plain and "Parrafo" in text.plain:
                    inline = [span for span in text.spans if isinstance(span.style, Style) and span.style.bgcolor]
                    self.assertTrue(inline)  # `codigo` con fondo s2

    async def test_listas_tabla_y_bloque_de_codigo(self) -> None:
        app = _MarkdownApp()
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: mensaje.size.height > 4)
            rendered = _rendered_text(mensaje)
            self.assertIn("- uno", rendered)
            self.assertIn("- anidado", rendered)
            self.assertIn("1. primero", rendered)
            self.assertIn("2. segundo", rendered)
            self.assertIn("python · y copiar", rendered)
            self.assertIn("x = 1", rendered)
            blocks = _blocks(mensaje)
            self.assertTrue(any(isinstance(block, Table) for block in blocks))
            self.assertTrue(any(isinstance(block, Panel) for block in blocks))

    async def test_streaming_de_parciales_repetidos(self) -> None:
        app = _MarkdownApp("")
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: mensaje.size.height >= 1)
            parciales = [
                "**Encont",
                "**Encontré el f",
                "**Encontré el fallo** y `cod",
                "**Encontré el fallo** y `codigo`",
            ]
            for parcial in parciales:
                mensaje.update_text(parcial)
                await pilot.pause()
            self.assertEqual(mensaje.text, parciales[-1])
            await _wait_until(pilot, lambda: "Encontré el fallo" in _rendered_text(mensaje))
            rendered = _rendered_text(mensaje)
            self.assertNotIn("**", rendered)

    async def test_markdown_incompleto_no_lanza(self) -> None:
        app = _MarkdownApp()
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: mensaje.size.height > 1)
            for parcial in ("```py\ncod", "> cita sin cerrar", "| a | b |\n|---", "[enlace]("):
                mensaje.update_text(parcial)
                await pilot.pause()
                self.assertEqual(mensaje.text, parcial)
            await _wait_until(pilot, lambda: mensaje.size.height >= 1)

    async def test_barrido_80x24_y_60x20(self) -> None:
        app = _MarkdownApp()
        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: "negrita" in _rendered_text(mensaje))
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                self.assertIn("negrita", _rendered_text(mensaje))


class KitContrastProbe(PilotTestCase):
    """Sonda AA del MarkdownMessage montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_markdown_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _MarkdownApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            mensaje = app.query_one(MarkdownMessage)
            await _wait_until(pilot, lambda: any(measure(mensaje)))
            capture("markdown-completo", mensaje)
            mensaje.update_text("`codigo` en linea y **negrita** y [enlace](http://x)")
            await pilot.pause()
            capture("markdown-inline", mensaje)
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                capture(f"markdown-{size[0]}", mensaje)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_markdown", "-k", "KitContrastProbe"],
        cwd=REPO_ROOT,
        env={
            **{key: value for key, value in os.environ.items() if key != "NO_COLOR"},
            "NEXO_THEME": request.param,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(
        next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("KIT_REPORT="))
    )


def test_markdown_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
