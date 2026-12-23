"""Pruebas Pilot del KeyHints del kit (F2/F3, tui-preview-spec secciones 3-4).

Pie de atajos con teclas en acento, estado del runtime a la derecha,
descripciones cortas y retira por prioridad en ancho estrecho, texto hostil
inerte y barrido 120x36/80x24/60x20, con sonda AA sobre estilos resueltos en
ambos temas.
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
from nexo.terminal.widgets.key_hints import KeyHint, KeyHints
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_HINTS = [
    KeyHint("Esc", "Detener", "Stop", priority=5),
    KeyHint("Ctrl+K", "Comandos", priority=4),
    KeyHint("Ctrl+O", "Conversaciones", "Conv.", priority=3),
    KeyHint("F3", "Bandeja", priority=2),
    KeyHint("Ctrl+B", "Panel", priority=1),
    KeyHint("F1", "Ayuda", priority=0),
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
    """Texto plano visible del widget (por sus strips renderizados)."""
    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


class _HintsApp(App[None]):
    """App minima del kit: SOLO el pie con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, hints: list[KeyHint] | None = None, status: str = "● runtime listo") -> None:
        super().__init__()
        self._hints = _HINTS if hints is None else hints
        self._status = status

    def compose(self) -> Any:
        yield KeyHints(self._hints, self._status, id="hints")


class KeyHintsBehavior(PilotTestCase):
    async def test_atajos_y_estado_a_la_derecha(self) -> None:
        app = _HintsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: "Comandos" in _rendered_text(hints))
            rendered = _rendered_text(hints)
            self.assertIn("Esc", rendered)
            self.assertIn("Detener", rendered)
            self.assertIn("F1", rendered)
            self.assertIn("● runtime listo", rendered)
            self.assertEqual(len(rendered.splitlines()), 1)
            # El estado queda en la ultima columna disponible
            self.assertTrue(rendered.rstrip().endswith("● runtime listo"))

    async def test_descripciones_cortas_bajo_84(self) -> None:
        app = _HintsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: "Conversaciones" in _rendered_text(hints))
            await pilot.resize_terminal(80, 24)
            await _wait_until(pilot, lambda: app.size.width == 80)
            await _wait_until(pilot, lambda: "Conv." in _rendered_text(hints))
            self.assertNotIn("Conversaciones", _rendered_text(hints))

    async def test_retira_por_prioridad_al_estrechar(self) -> None:
        app = _HintsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: "Ayuda" in _rendered_text(hints))
            await pilot.resize_terminal(50, 20)
            await _wait_until(pilot, lambda: app.size.width == 50)
            await pilot.pause(0.1)
            rendered = _rendered_text(hints)
            self.assertIn("…", rendered)  # cayo algo
            self.assertNotIn("F1", rendered)  # prioridad 0: la primera en caer
            self.assertIn("Esc", rendered)  # prioridad 5: la ultima en caer
            self.assertIn("● runtime listo", rendered)  # el estado nunca se retira
            # Al volver al ancho, todos vuelven
            await pilot.resize_terminal(120, 36)
            await _wait_until(pilot, lambda: app.size.width == 120)
            await _wait_until(pilot, lambda: "F1" in _rendered_text(hints))
            self.assertNotIn("…", _rendered_text(hints))

    async def test_sin_atajos_y_texto_hostil(self) -> None:
        hostiles = [
            KeyHint("[b]K[/b]", "[bold]pwn[/bold]\x9b0m\x1b]50;t\x07"),
            KeyHint("Esc", "Dete\x1b[31mrner"),
        ]
        app = _HintsApp(hostiles, status="● ok[/color]")
        async with app.run_test(size=(120, 36)) as pilot:
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: "pwn" in _rendered_text(hints))
            rendered = _rendered_text(hints)
            self.assertIn("[b]K[/b]", rendered)  # corchetes literales
            self.assertIn("[bold]pwn[/bold]", rendered)
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\x9b", rendered)
            self.assertEqual(len(rendered.splitlines()), 1)
        vacio = _HintsApp([], status="")
        async with vacio.run_test(size=(120, 36)) as pilot:
            hints = vacio.query_one(KeyHints)
            await _wait_until(pilot, lambda: hints.is_mounted)
            await pilot.pause()
            self.assertEqual(_rendered_text(hints).strip(), "")

    async def test_set_hints_y_set_status_en_vivo(self) -> None:
        app = _HintsApp([], "")
        async with app.run_test(size=(120, 36)) as pilot:
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: hints.is_mounted)
            hints.set_hints([KeyHint("Ctrl+G", "Editor externo")])
            await _wait_until(pilot, lambda: "Editor externo" in _rendered_text(hints))
            hints.set_status("● sincronizando")
            await _wait_until(pilot, lambda: "● sincronizando" in _rendered_text(hints))
            self.assertEqual(len(hints.hints), 1)
            self.assertEqual(hints.status, "● sincronizando")


class KitContrastProbe(PilotTestCase):
    """Sonda AA del KeyHints montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_keyhints_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _HintsApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: any(measure(hints)))
            capture("hints-completo", hints)
            for size in ((80, 24), (60, 20), (50, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                capture(f"hints-{size[0]}", hints)  # incluye "…" y estado
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_keyhints", "-k", "KitContrastProbe"],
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


def test_keyhints_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
