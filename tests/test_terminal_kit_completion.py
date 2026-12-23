"""Pruebas Pilot del CompletionPopup del kit (F3, tui-preview-spec).

Filtrado en vivo, navegacion por teclado, aceptar con Tab/Enter y clic,
cerrar con Esc, estados Buscando.../Sin resultados, ventana scrollable con
mas de 8 items, texto hostil inerte y barrido 120x36/80x24/60x20, con sonda
AA sobre estilos resueltos en ambos temas.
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
from textual.app import App
from textual.geometry import Region

from nexo.terminal.theme.styles import APP_CSS
from nexo.terminal.widgets.completion_popup import CompletionItem, CompletionPopup
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_ITEMS = [
    CompletionItem("/attach", hint="Adjuntar un archivo"),
    CompletionItem("/clear", hint="Vaciar la conversacion"),
    CompletionItem("/effort", hint="Cambiar esfuerzo del modelo"),
    CompletionItem("/exit", hint="Salir de Nexo"),
    CompletionItem("/help", hint="Mostrar ayuda"),
    CompletionItem("/model", hint="Elegir modelo"),
    CompletionItem("/new", hint="Conversacion nueva"),
    CompletionItem("/sessions", hint="Listar conversaciones"),
    CompletionItem("/status", hint="Estado del runtime"),
    CompletionItem("/theme", hint="Cambiar tema claro/oscuro"),
]


def _selected_value(popup: CompletionPopup) -> str | None:
    """Valor del item bajo el cursor (``None`` sin resultados)."""
    selected = popup.selected
    return selected.value if selected is not None else None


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
    """Texto plano visible del widget (por sus strips renderizados).

    Usa la region externa del widget: ``size`` excluye borde y padding y con
    ``border: tall`` recortaria solo la linea del borde superior.
    """
    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


class _PopupApp(App[None]):
    """App minima del kit: SOLO el popup con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, items: list[CompletionItem] | None = None) -> None:
        super().__init__()
        self._items = _ITEMS if items is None else items
        self.events: list[tuple[str, str]] = []

    def compose(self) -> Any:
        yield CompletionPopup("command", self._items, id="popup")

    def on_completion_popup_accepted(self, event: CompletionPopup.Accepted) -> None:
        self.events.append(("accepted", event.item.value))

    def on_completion_popup_dismissed(self, event: CompletionPopup.Dismissed) -> None:
        self.events.append(("dismissed", event.kind))


class CompletionBehavior(PilotTestCase):
    async def test_lista_y_filtrado_en_vivo(self) -> None:
        app = _PopupApp()
        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            self.assertIn("/sessions", _rendered_text(popup))
            popup.set_query("se")
            await _wait_until(pilot, lambda: "/sessions" in _rendered_text(popup))
            rendered = _rendered_text(popup)
            self.assertNotIn("/attach", rendered)
            self.assertNotIn("/status", rendered)  # "se" solo casa con /sessions
            self.assertEqual(_selected_value(popup), "/sessions")

    async def test_teclado_navega_acepta_y_cierra(self) -> None:
        app = _PopupApp()
        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            popup.focus()
            await _wait_until(pilot, lambda: popup.has_focus)
            await pilot.press("down", "down")
            await _wait_until(pilot, lambda: _selected_value(popup) == "/effort")
            await pilot.press("enter")
            await _wait_until(pilot, lambda: ("accepted", "/effort") in app.events)
            await pilot.press("end")
            await _wait_until(pilot, lambda: _selected_value(popup) == "/theme")
            await pilot.press("tab")
            await _wait_until(pilot, lambda: ("accepted", "/theme") in app.events)
            await pilot.press("home")
            await _wait_until(pilot, lambda: _selected_value(popup) == "/attach")
            await pilot.press("escape")
            await _wait_until(pilot, lambda: ("dismissed", "command") in app.events)

    async def test_ventana_con_mas_de_ocho_items(self) -> None:
        app = _PopupApp()
        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            self.assertIn("/sessions", _rendered_text(popup))  # octavo item
            self.assertNotIn("/status", _rendered_text(popup))  # noveno, fuera
            popup.action_cursor_end()
            await _wait_until(pilot, lambda: "/theme" in _rendered_text(popup))
            self.assertNotIn("/attach", _rendered_text(popup))  # la ventana bajo

    async def test_sin_resultados_y_buscando(self) -> None:
        app = _PopupApp()
        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            popup.set_query("zzz")
            await _wait_until(pilot, lambda: "Sin resultados" in _rendered_text(popup))
            self.assertIsNone(popup.selected)
            popup.focus()
            await pilot.press("enter")  # sin resultados: no publica
            await pilot.pause()
            self.assertNotIn(("accepted", "zzz"), app.events)
            popup.set_loading(True)
            await _wait_until(pilot, lambda: "Buscando..." in _rendered_text(popup))
            self.assertIsNone(popup.selected)
            popup.set_loading(False)
            await _wait_until(pilot, lambda: "Sin resultados" in _rendered_text(popup))

    async def test_clic_acepta_la_fila(self) -> None:
        app = _PopupApp()
        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            # Fila 2 del contenido (item 1, "/clear"); +1 del borde tall.
            await pilot.click(CompletionPopup, offset=(6, 2))
            await _wait_until(pilot, lambda: any(kind == "accepted" for kind, _ in app.events))
            accepted = [value for kind, value in app.events if kind == "accepted"]
            self.assertEqual(accepted, ["/clear"])

    async def test_popup_vacio_y_texto_hostil(self) -> None:
        items = [
            CompletionItem("/cmd"),
            CompletionItem("/largo/" + "x" * 80, "/largo/x" + "…", "pista " + "y" * 40),
            CompletionItem("/hostil[/b]", "[bold]pwn[/bold]\x9b0m\x1b]50;t\x07\r\nsalto", "[i]hint[/i]"),
        ]
        app = _PopupApp(items)
        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "pwn" in _rendered_text(popup))
            rendered = _rendered_text(popup)
            self.assertIn("[bold]pwn[/bold]", rendered)  # corchetes literales
            self.assertIn("[i]hint[/i]", rendered)
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\x9b", rendered)
            for line in rendered.splitlines():
                self.assertLessEqual(len(line), 120)  # nada desborda el ancho
        vacio = _PopupApp([])
        async with vacio.run_test(size=(120, 36)) as pilot:
            popup = vacio.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: "Sin resultados" in _rendered_text(popup))


class KitContrastProbe(PilotTestCase):
    """Sonda AA del CompletionPopup montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_popup_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _PopupApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            popup = app.query_one(CompletionPopup)
            await _wait_until(pilot, lambda: any(measure(popup)))
            capture("popup-lista", popup)
            popup.focus()
            await _wait_until(pilot, lambda: popup.has_focus)
            await pilot.pause()
            capture("popup-foco", popup)  # borde de acento + item resaltado
            popup.set_query("zzz")
            await _wait_until(pilot, lambda: "Sin resultados" in _rendered_text(popup))
            capture("popup-vacio", popup)
            popup.set_query("")
            popup.set_loading(True)
            await _wait_until(pilot, lambda: "Buscando..." in _rendered_text(popup))
            capture("popup-buscando", popup)
            popup.set_loading(False)
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                capture(f"popup-{size[0]}", popup)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_completion", "-k", "KitContrastProbe"],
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


def test_popup_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
