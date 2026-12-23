"""Pruebas Pilot del TurnSteps del kit F2/F3 (tui-preview-spec).

Cabecera plegable, filas con iconos, alternado con Enter/clic y modo
compacto automatico por debajo de 84 columnas, en 120x36 + barrido
80x24/60x20, con sonda AA sobre estilos resueltos con ``measure()`` de
``tests/terminal_contrast_utils.py`` en ambos temas (proceso aparte).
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
from nexo.terminal.widgets.turn_steps import StepRow, TurnSteps, format_seconds
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_PASOS = [
    StepRow("ok", "Leer", "nexo/auth.py · tests/test_auth.py", "2 archivos", 0.2),
    StepRow("ok", "Leer", "docs/auth.md", "1 archivo", 0.1),
    StepRow("ok", "Buscar", "«password ==» en nexo/", "1 resultado", 0.1),
    StepRow("bad", "Ejecutar pytest", "-q tests/test_auth.py", "1 fallo", 12.8),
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
    region = Region(0, 0, widget.size.width, max(widget.size.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


class _StepsApp(App[None]):
    """App minima del kit: SOLO los pasos con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, steps: list[StepRow] | None = None) -> None:
        super().__init__()
        self._steps = _PASOS if steps is None else steps

    def compose(self) -> Any:
        yield TurnSteps(self._steps, id="steps")


class StepsBehavior(PilotTestCase):
    async def test_cabecera_y_filas(self) -> None:
        app = _StepsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            steps = app.query_one(TurnSteps)
            await _wait_until(pilot, lambda: "pytest" in _rendered_text(steps))
            rendered = _rendered_text(steps)
            self.assertIn("▾ 4 pasos", rendered)
            self.assertIn("13,2 s", rendered)  # 0,2 + 0,1 + 0,1 + 12,8
            self.assertIn("✓", rendered)
            self.assertIn("✗", rendered)
            self.assertIn("Ejecutar pytest", rendered)
            self.assertIn("12,8 s", rendered)

    async def test_enter_y_clic_alternan(self) -> None:
        app = _StepsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            steps = app.query_one(TurnSteps)
            await _wait_until(pilot, lambda: "pytest" in _rendered_text(steps))
            steps.focus()
            await _wait_until(pilot, lambda: steps.has_focus)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: "▸ 4 pasos" in _rendered_text(steps))
            self.assertNotIn("Ejecutar pytest", _rendered_text(steps))
            await pilot.click(TurnSteps)
            await _wait_until(pilot, lambda: "▾ 4 pasos" in _rendered_text(steps))

    async def test_compacto_automatico_bajo_84_columnas(self) -> None:
        app = _StepsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            steps = app.query_one(TurnSteps)
            await _wait_until(pilot, lambda: "▾ 4 pasos" in _rendered_text(steps))
            self.assertFalse(steps.compact)
            await pilot.resize_terminal(80, 24)
            await _wait_until(pilot, lambda: app.size.width == 80)
            await _wait_until(pilot, lambda: "▸ 4 pasos" in _rendered_text(steps))
            await _wait_until(pilot, lambda: "leer 2" in _rendered_text(steps))
            self.assertIn("ejecutar pytest ✗", _rendered_text(steps))
            await pilot.resize_terminal(60, 20)
            await _wait_until(pilot, lambda: app.size.width == 60)
            await _wait_until(pilot, lambda: "▸ 4 pasos" in _rendered_text(steps))
            # Al volver a 120 el formato vuelve al ancho, plegado hasta que el usuario abra.
            await pilot.resize_terminal(120, 36)
            await _wait_until(pilot, lambda: app.size.width == 120)
            await _wait_until(pilot, lambda: "13,2 s" in _rendered_text(steps))
            self.assertNotIn("leer 2", _rendered_text(steps))
            steps.focus()
            await pilot.press("enter")
            await _wait_until(pilot, lambda: "▾ 4 pasos" in _rendered_text(steps))

    async def test_format_seconds_y_turno_largo(self) -> None:
        """format_seconds puro y un turno con muchos pasos sin romper nada."""
        self.assertEqual(format_seconds(0.2), "0,2 s")
        self.assertEqual(format_seconds(18.0), "18 s")
        self.assertEqual(format_seconds(75.0), "1:15")
        self.assertEqual(format_seconds(0.0), "0 s")
        self.assertEqual(format_seconds(-3.0), "0 s")
        muchos = [StepRow("ok", "Leer", f"archivo_{numero}.py", "", 0.1) for numero in range(30)]
        muchos.append(StepRow("running", "Ejecutar", "pytest -q", "", 61.0))
        app = _StepsApp(muchos)
        async with app.run_test(size=(120, 36)) as pilot:
            steps = app.query_one(TurnSteps)
            await _wait_until(pilot, lambda: "31 pasos" in _rendered_text(steps))
            rendered = _rendered_text(steps)
            self.assertIn("1:01", rendered)  # duracion del paso en curso
            self.assertIn("31 pasos · 1:04", rendered)  # total 30 * 0,1 + 61,0 en m:ss
            await pilot.resize_terminal(80, 24)
            await _wait_until(pilot, lambda: "leer 30" in _rendered_text(steps))

    async def test_set_steps_reemplaza_y_toleran_estados_desconocidos(self) -> None:
        app = _StepsApp([])
        async with app.run_test(size=(120, 36)) as pilot:
            steps = app.query_one(TurnSteps)
            await _wait_until(pilot, lambda: "0 pasos" in _rendered_text(steps))
            steps.set_steps(
                [StepRow("running", "Corregir", "nexo/auth.py", "", 0.0), StepRow("raro", "X", "", "", 0.0)]
            )
            await _wait_until(pilot, lambda: "2 pasos" in _rendered_text(steps))
            rendered = _rendered_text(steps)
            self.assertIn("◐", rendered)  # en curso
            self.assertIn("·", rendered)  # estado desconocido -> pendiente
            self.assertEqual(steps.steps[0].verb, "Corregir")


class KitContrastProbe(PilotTestCase):
    """Sonda AA del TurnSteps montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_steps_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _StepsApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            steps = app.query_one(TurnSteps)
            await _wait_until(pilot, lambda: any(measure(steps)))
            capture("steps-expandido", steps)
            steps.set_expanded(False)
            await _wait_until(pilot, lambda: "▸ 4 pasos" in _rendered_text(steps))
            capture("steps-plegado", steps)
            steps.set_expanded(True)
            steps.focus()
            await _wait_until(pilot, lambda: steps.has_focus)
            await pilot.pause()
            capture("steps-foco", steps)  # fondo $accw
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                capture(f"steps-{size[0]}", steps)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_steps", "-k", "KitContrastProbe"],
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


def test_steps_cumplen_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
