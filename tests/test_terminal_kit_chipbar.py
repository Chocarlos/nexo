"""Pruebas Pilot del ChipBar del kit (F3, tui-preview-spec secciones 3-4).

Seleccion por teclado saltando deshabilitados, activacion con Enter y clic,
estados normal/alerta/deshabilitado, recorte con ``+N`` en ancho estrecho,
texto hostil inerte y barrido 120x36/80x24/60x20, con sonda AA sobre
estilos resueltos (``measure()`` de ``tests/terminal_contrast_utils.py``)
en ambos temas via proceso aparte.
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
from nexo.terminal.widgets.chip_bar import Chip, ChipBar
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_CHIPS = [
    Chip("model", "qwen2.5:7b", "qwen"),
    Chip("effort", "esfuerzo medio", "medio"),
    Chip("mode", "modo conversacion", "charla"),
    Chip("perms", "permisos pedir", "pedir"),
    Chip("net", "red solo local", "local", state="alert"),
    Chip("attach", "adjuntos 2", "adj 2", state="disabled"),
    Chip("context", "contexto 34%", "ctx 34%"),
]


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

    Usa la region externa del widget: ``size`` excluye borde y padding.
    """
    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


class _ChipApp(App[None]):
    """App minima del kit: SOLO la barra de chips con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, chips: list[Chip] | None = None) -> None:
        super().__init__()
        self._chips = _CHIPS if chips is None else chips
        self.events: list[tuple[str, str]] = []

    def compose(self) -> Any:
        yield ChipBar(self._chips, id="chips")

    def on_chip_bar_chip_selected(self, event: ChipBar.ChipSelected) -> None:
        self.events.append(("selected", event.kind))

    def on_chip_bar_chip_activated(self, event: ChipBar.ChipActivated) -> None:
        self.events.append(("activated", event.kind))


class ChipBarBehavior(PilotTestCase):
    async def test_render_y_estados(self) -> None:
        app = _ChipApp()
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "qwen2.5:7b" in _rendered_text(bar))
            rendered = _rendered_text(bar)
            self.assertIn("[esfuerzo medio]", rendered)
            self.assertIn("[red solo local]", rendered)
            self.assertIn("[adjuntos 2]", rendered)
            self.assertIn("[contexto 34%]", rendered)
            self.assertEqual(len(rendered.splitlines()), 1)

    async def test_teclado_selecciona_salta_deshabilitado_y_activa(self) -> None:
        app = _ChipApp()
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "qwen2.5:7b" in _rendered_text(bar))
            bar.focus()
            await _wait_until(pilot, lambda: bar.has_focus)
            await pilot.press("right")
            await _wait_until(pilot, lambda: bar.selected_index == 0)
            self.assertEqual(app.events, [("selected", "model")])
            await pilot.press("enter")
            await _wait_until(pilot, lambda: ("activated", "model") in app.events)
            await pilot.press("end")
            await _wait_until(pilot, lambda: bar.selected_index == 6)  # salta "attach"
            self.assertNotIn(("selected", "attach"), app.events)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: ("activated", "context") in app.events)
            await pilot.press("home")
            await _wait_until(pilot, lambda: bar.selected_index == 0)
            await pilot.press("left")  # ya esta al principio: no hace nada
            await pilot.pause()
            self.assertEqual(app.events.count(("selected", "model")), 2)

    async def test_enter_sobre_deshabilitado_no_publica(self) -> None:
        chips = [Chip("a", "Uno"), Chip("b", "Dos", state="disabled")]
        app = _ChipApp(chips)
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "Uno" in _rendered_text(bar))
            bar.select(1)  # programatico ignora el deshabilitado
            self.assertIsNone(bar.selected_index)
            bar._cursor = 1  # forzado: el teclado tampoco debe activarlo
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(app.events, [])

    async def test_clic_activa_y_respeta_deshabilitado(self) -> None:
        app = _ChipApp()
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "qwen2.5:7b" in _rendered_text(bar))
            await pilot.click(ChipBar, offset=(4, 0))  # dentro de [qwen2.5:7b]
            await _wait_until(pilot, lambda: ("activated", "model") in app.events)
            start, end, index = bar._ranges[5]  # "adjuntos 2" (deshabilitado)
            await pilot.click(ChipBar, offset=((start + end) // 2, 0))
            await pilot.pause(0.05)
            self.assertNotIn(("activated", "attach"), app.events)

    async def test_recorte_en_estrecho_con_mas_chips(self) -> None:
        app = _ChipApp()
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "contexto 34%" in _rendered_text(bar))
            await pilot.resize_terminal(60, 20)
            await _wait_until(pilot, lambda: app.size.width == 60)
            await _wait_until(pilot, lambda: "ctx 34%" in _rendered_text(bar) or "+2" in _rendered_text(bar))
            rendered = _rendered_text(bar)
            self.assertNotIn("esfuerzo medio]", rendered)  # etiqueta larga fuera
            self.assertNotIn("modo conversacion]", rendered)
            self.assertEqual(len(rendered), 60)  # fila unica del ancho exacto
            # Navegacion confinada a lo visible
            bar.focus()
            await _wait_until(pilot, lambda: bar.has_focus)
            await pilot.press("end")
            await pilot.pause()
            assert bar.selected_index is not None
            self.assertIn(bar.selected_index, [index for _, _, index in bar._ranges])

    async def test_barra_vacia_no_rompe(self) -> None:
        app = _ChipApp([])
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: bar.is_mounted)
            bar.focus()
            await pilot.press("right", "enter", "home", "end")
            await pilot.pause()
            self.assertIsNone(bar.selected_index)
            self.assertEqual(app.events, [])

    async def test_datos_largos_y_texto_hostil_son_inertes(self) -> None:
        chips = [
            Chip("largo", "x" * 60),
            Chip("hostil", "[bold]pwn[/bold]\x9b0m\x1b]50;title\x07\r\nsaltos"),
        ]
        app = _ChipApp(chips)
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "pwn" in _rendered_text(bar))
            rendered = _rendered_text(bar)
            self.assertEqual(len(rendered.splitlines()), 1)
            self.assertIn("[bold]pwn[/bold]", rendered)  # el corchete es literal
            self.assertIn("saltos", rendered)  # el salto de linea se aplana, sin romper la fila
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\x9b", rendered)
            await pilot.resize_terminal(60, 20)
            await _wait_until(pilot, lambda: app.size.width == 60)
            await _wait_until(pilot, lambda: "…" in _rendered_text(bar))
            self.assertEqual(len(_rendered_text(bar).splitlines()), 1)  # sigue en una fila

    async def test_set_chips_refresca_en_vivo(self) -> None:
        app = _ChipApp([Chip("model", "qwen2.5:7b")])
        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: "qwen2.5:7b" in _rendered_text(bar))
            bar.set_chips([Chip("model", "llama3.2:3b"), Chip("context", "contexto 80%", "ctx 80%")])
            await _wait_until(pilot, lambda: "llama3.2:3b" in _rendered_text(bar))
            self.assertIn("contexto 80%", _rendered_text(bar))
            self.assertEqual(len(bar.chips), 2)


class KitContrastProbe(PilotTestCase):
    """Sonda AA del ChipBar montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_chipbar_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _ChipApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            bar = app.query_one(ChipBar)
            await _wait_until(pilot, lambda: any(measure(bar)))
            capture("chips-normal", bar)
            bar.focus()
            await pilot.press("home")
            await _wait_until(pilot, lambda: bar.selected_index == 0)
            await pilot.pause()
            capture("chips-seleccion-foco", bar)  # accf/onf
            bar.blur()  # pierde el foco sin desmontar: seleccion en reposo
            await pilot.pause()
            capture("chips-seleccion-reposo", bar)  # accw/text
            bar.select(4)  # chip de alerta
            await pilot.pause()
            capture("chips-alerta-seleccionado", bar)  # badw/bad
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                capture(f"chips-{size[0]}", bar)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_chipbar", "-k", "KitContrastProbe"],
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


def test_chipbar_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
