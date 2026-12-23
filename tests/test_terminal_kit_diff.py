"""Pruebas Pilot del DiffView del kit F2/F3 (tui-preview-spec).

Diff unificado con numero de linea, colores add/del del diseno, cabecera
+N −M, limite de lineas con indicador y modo completo; tolera vacios,
binarios y malformados. 120x36 + barrido 80x24/60x20, con sonda AA sobre
estilos resueltos con ``measure()`` de ``tests/terminal_contrast_utils.py``
en ambos temas (proceso aparte por tema).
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
from nexo.terminal.widgets.diff_view import DiffView
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_DIFF = """\
--- a/nexo/auth.py
+++ b/nexo/auth.py
@@ -40,3 +40,4 @@
 user = users.find(email)
-if user.password == pwd:
+if verify(user.hash, pwd):
+    audit(user)
     return issue_session(user)
"""


def _diff_de(lenias: int) -> str:
    """Diff con ``lenias`` lineas de cuerpo para probar el limite."""
    cuerpo = "\n".join(f"+linea {numero}" for numero in range(lenias))
    return f"--- a/f\n+++ b/f\n@@ -0,0 +1,{lenias} @@\n{cuerpo}\n"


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


class _DiffApp(App[None]):
    """App minima del kit: SOLO el diff con el CSS real de la cara."""

    CSS = APP_CSS

    def __init__(self, diff: str = _DIFF, *, max_lines: int | None = 12) -> None:
        super().__init__()
        self._diff = diff
        self._max_lines = max_lines

    def compose(self) -> Any:
        yield DiffView(self._diff, max_lines=self._max_lines, id="diff")


class DiffBehavior(PilotTestCase):
    async def test_hunk_con_prefijos_de_cabecera_y_controles(self) -> None:
        contenido = "--- a/f\n+++ b/f\n@@ -7,2 +7,2 @@\n--- borrado\n+++ nuevo\x1b[2J\n contexto"
        app = _DiffApp(contenido)
        async with app.run_test(size=(80, 24)) as pilot:
            diff = app.query_one(DiffView)
            await _wait_until(pilot, lambda: "contexto" in _rendered_text(diff))
            rendered = _rendered_text(diff)
            self.assertIn("+1 −1", rendered)
            self.assertIn("7 - -- borrado", rendered)
            self.assertIn(r"7 + ++ nuevo\x1b[2J", rendered)
            self.assertRegex(rendered, r"8\s+contexto")
            self.assertNotIn("\x1b", rendered)

    async def test_cabecera_numeros_y_lineas(self) -> None:
        app = _DiffApp()
        async with app.run_test(size=(120, 36)) as pilot:
            diff = app.query_one(DiffView)
            await _wait_until(pilot, lambda: "−1" in _rendered_text(diff))
            rendered = _rendered_text(diff)
            self.assertIn("+2 −1", rendered)
            self.assertIn("- if user.password == pwd:", rendered)
            self.assertIn("+ if verify(user.hash, pwd):", rendered)
            self.assertIn("user = users.find(email)", rendered)
            # El numero de linea acompana a cada fila (gutter alineado).
            self.assertRegex(rendered, r"40\s+user = users\.find\(email\)")

    async def test_limite_con_indicador_y_modo_completo(self) -> None:
        app = _DiffApp(_diff_de(20), max_lines=12)
        async with app.run_test(size=(120, 36)) as pilot:
            diff = app.query_one(DiffView)
            await _wait_until(pilot, lambda: "lineas mas" in _rendered_text(diff))
            rendered = _rendered_text(diff)
            self.assertIn("… 11 lineas mas", rendered)  # 23 filas - 12 visibles
            self.assertNotIn("+ linea 19", rendered)
            diff.toggle_full()
            await _wait_until(pilot, lambda: "+ linea 19" in _rendered_text(diff))
            self.assertNotIn("lineas mas", _rendered_text(diff))
            diff.toggle_full()
            await _wait_until(pilot, lambda: "lineas mas" in _rendered_text(diff))
            # Enter con el foco tambien alterna.
            diff.focus()
            await _wait_until(pilot, lambda: diff.has_focus)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: "+ linea 19" in _rendered_text(diff))
            # El clic en la tarjeta conmuta igual (on_click -> toggle_full).
            await pilot.click(DiffView)
            await _wait_until(pilot, lambda: "lineas mas" in _rendered_text(diff))

    async def test_vacio_binario_y_malformado_no_lanzan(self) -> None:
        for contenido in (
            "",
            "Binary files a/x.png and b/x.png differ",
            "GIT binary patch",
            "basura sin hunk\n@@ roto",
        ):
            app = _DiffApp(contenido)
            async with app.run_test(size=(120, 36)) as pilot:
                diff = app.query_one(DiffView)
                await _wait_until(pilot, lambda diff=diff: diff.size.height >= 1)
                diff.set_diff(contenido + "\nmas")
                await pilot.pause()
                self.assertEqual(diff.diff, contenido + "\nmas")
                diff.toggle_full()
                await pilot.pause()
                self.assertTrue(diff.full_view)

    async def test_linea_muy_larga_no_rompe_el_render(self) -> None:
        """Una linea de diff de 500 caracteres se acota al ancho sin lanzar."""
        larga = "x" * 500
        contenido = f"--- a/f\n+++ b/f\n@@ -1,1 +1,2 @@\n contexto\n+{larga}\n"
        app = _DiffApp(contenido)
        async with app.run_test(size=(60, 20)) as pilot:
            vista = app.query_one(DiffView)
            await _wait_until(pilot, lambda: "+1 −0" in _rendered_text(vista))
            # Ninguna linea visible supera el ancho del widget (60 columnas).
            self.assertLessEqual(max(len(linea) for linea in _rendered_text(vista).splitlines()), 60)

    async def test_barrido_80x24_y_60x20(self) -> None:
        app = _DiffApp()
        async with app.run_test(size=(120, 36)) as pilot:
            diff = app.query_one(DiffView)
            await _wait_until(pilot, lambda: "+2 −1" in _rendered_text(diff))
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                self.assertIn("- if user.password", _rendered_text(diff))


class KitContrastProbe(PilotTestCase):
    """Sonda AA del DiffView montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_diff_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _DiffApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            diff = app.query_one(DiffView)
            await _wait_until(pilot, lambda: any(measure(diff)))
            capture("diff-completo", diff)
            diff.focus()
            await _wait_until(pilot, lambda: diff.has_focus)
            await pilot.pause()
            capture("diff-foco", diff)  # fondo $accw
            diff.blur()
            await pilot.pause()
            diff.set_diff(_diff_de(30))
            await _wait_until(pilot, lambda: "lineas mas" in _rendered_text(diff))
            capture("diff-limitado", diff)
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                capture(f"diff-{size[0]}", diff)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_diff", "-k", "KitContrastProbe"],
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


def test_diff_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
