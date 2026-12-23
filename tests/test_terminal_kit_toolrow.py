"""Pruebas Pilot del ToolRow del kit (F2/F3, tui-preview-spec seccion 3).

Estados en curso/ok/fallo, resumen acotado con recorte del objetivo, detalle
expandible con Enter/clic (solo si hay detalle), refresco en vivo del turno,
texto hostil inerte y barrido 120x36/80x24/60x20, con sonda AA sobre estilos
resueltos en ambos temas.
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
from nexo.terminal.widgets.tool_row import ToolRow
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_DETALLE = [
    "============================= test session starts =============================",
    "collected 3 items",
    "tests/test_auth.py ..F                                                     [100%]",
    "================================== FAILURES ==================================",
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


class _RowApp(App[None]):
    """App minima del kit: SOLO la fila con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, **kwargs: Any) -> None:
        super().__init__()
        self._kwargs = kwargs

    def compose(self) -> Any:
        yield ToolRow(id="row", **self._kwargs)


class ToolRowBehavior(PilotTestCase):
    async def test_fila_y_estados(self) -> None:
        app = _RowApp(status="ok", verb="Leer", target="nexo/auth.py", summary="2 archivos", seconds=0.2)
        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: "nexo/auth.py" in _rendered_text(row))
            rendered = _rendered_text(row)
            self.assertIn("✓", rendered)
            self.assertIn("Leer", rendered)
            self.assertIn("2 archivos", rendered)
            self.assertIn("0,2 s", rendered)
            self.assertEqual(len(rendered.splitlines()), 1)  # sin detalle no hay flecha
            self.assertFalse(row.expanded)
            row.set_status("bad")
            await _wait_until(pilot, lambda: "✗" in _rendered_text(row))
            row.set_status("running")
            await _wait_until(pilot, lambda: "◐" in _rendered_text(row))
            row.set_status("desconocido")
            await _wait_until(pilot, lambda: "·" in _rendered_text(row))

    async def test_detalle_expandible_con_enter_y_clic(self) -> None:
        app = _RowApp(
            status="bad",
            verb="Ejecutar pytest",
            target="-q tests/test_auth.py",
            summary="1 fallo",
            seconds=12.8,
            detail=_DETALLE,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: "pytest" in _rendered_text(row))
            self.assertTrue(row.has_detail)
            self.assertIn("▸", _rendered_text(row))  # plegado
            row.focus()
            await _wait_until(pilot, lambda: row.has_focus)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: row.expanded)
            rendered = _rendered_text(row)
            self.assertIn("▾", rendered)
            self.assertIn("FAILURES", rendered)
            self.assertIn("collected 3 items", rendered)
            self.assertGreater(len(rendered.splitlines()), 1)
            await pilot.press("enter")  # vuelve a plegar
            await _wait_until(pilot, lambda: not row.expanded)
            self.assertNotIn("FAILURES", _rendered_text(row))
            await pilot.click(ToolRow)
            await _wait_until(pilot, lambda: row.expanded)

    async def test_sin_detalle_no_ofrece_expandir(self) -> None:
        app = _RowApp(status="ok", verb="Buscar", target="«password ==» en nexo/", summary="1 resultado")
        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: "Buscar" in _rendered_text(row))
            self.assertFalse(row.has_detail)
            row.focus()
            await pilot.press("enter")
            await pilot.click(ToolRow)
            await pilot.pause()
            self.assertFalse(row.expanded)
            self.assertNotIn("▸", _rendered_text(row))

    async def test_objetivo_largo_se_recorta_en_una_fila(self) -> None:
        app = _RowApp(status="running", verb="Ejecutar", target="x" * 200, summary="esperando", seconds=3.0)
        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: "Ejecutar" in _rendered_text(row))
            await pilot.pause(0.1)
            rendered = _rendered_text(row)
            self.assertEqual(len(rendered.splitlines()), 1)
            self.assertIn("…", rendered)
            self.assertIn("3 s", rendered)
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause(0.1)
                rendered = _rendered_text(row)
                self.assertEqual(len(rendered.splitlines()), 1, size)
                self.assertIn("esperando", rendered)  # el resumen sobrevive
                self.assertIn("…", rendered)

    async def test_detalle_hostil_es_inerte(self) -> None:
        detalle = [
            "[bold]rojo[/bold]\x9b0m\x1b[31m y secuencia",
            "\x1b]50;titulo\x07" + "y" * 130,
        ]
        app = _RowApp(status="ok", verb="Leer", target="salida.log", detail=detalle)
        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: "salida.log" in _rendered_text(row))
            row.toggle_detail()
            await _wait_until(pilot, lambda: row.expanded)
            rendered = _rendered_text(row)
            self.assertIn("[bold]rojo[/bold]", rendered)  # corchete literal
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\x9b", rendered)
            for line in rendered.splitlines():
                self.assertLessEqual(len(line), 120)

    async def test_set_detalle_vacia_y_pliega(self) -> None:
        app = _RowApp(status="ok", verb="Leer", target="a.py", detail=["linea"])
        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: "a.py" in _rendered_text(row))
            row.toggle_detail()
            await _wait_until(pilot, lambda: row.expanded)
            row.set_detalle(None)
            await _wait_until(pilot, lambda: not row.has_detail and not row.expanded)
            self.assertNotIn("linea", _rendered_text(row))


class KitContrastProbe(PilotTestCase):
    """Sonda AA del ToolRow montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_toolrow_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _RowApp(
            status="ok",
            verb="Leer",
            target="nexo/auth.py",
            summary="2 archivos",
            seconds=0.2,
            detail=_DETALLE,
        )
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            row = app.query_one(ToolRow)
            await _wait_until(pilot, lambda: any(measure(row)))
            capture("row-ok", row)
            for status in ("running", "bad", "pending"):
                row.set_status(status)
                await _wait_until(pilot, lambda status=status: status == row.status)
                await pilot.pause()
            capture("row-estados", row)
            row.toggle_detail()
            await _wait_until(pilot, lambda: row.expanded)
            capture("row-detalle", row)  # lineas sobre panel2
            row.focus()
            await _wait_until(pilot, lambda: row.has_focus)
            await pilot.pause()
            capture("row-foco", row)  # fondo $accw
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                capture(f"row-{size[0]}", row)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_toolrow", "-k", "KitContrastProbe"],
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


def test_toolrow_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
