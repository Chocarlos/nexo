"""Pruebas Pilot del Composer del kit F2/F3 (tui-preview-spec).

Comportamiento en 120x36 (+ barrido 80x24/60x20) y sonda AA sobre estilos
resueltos con ``measure()`` de ``tests/terminal_contrast_utils.py`` en los
tres tamanos y en ambos temas (proceso aparte por tema, como
``tests/test_terminal_contrast.py``).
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
from textual import events
from textual.app import App
from textual.binding import Binding

from nexo.terminal.theme.styles import APP_CSS
from nexo.terminal.widgets.composer import Composer
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]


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


class _ComposerApp(App[None]):
    """App minima del kit: SOLO el compositor con el CSS real de la cara.

    ``AUTO_FOCUS = None`` deja el compositor sin foco al arrancar para poder
    probar el placeholder (que solo se pinta sin foco y sin texto).
    """

    CSS = APP_CSS

    AUTO_FOCUS = None

    BINDINGS = [
        Binding("ctrl+c", "grab_ctrl_c", "ctrl+c", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.submitted: list[str] = []
        self.triggers: list[tuple[str, str]] = []
        self.ctrl_c_reached = False

    def compose(self) -> Any:
        yield Composer(id="composer")

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        self.submitted.append(event.value)

    def on_composer_trigger(self, event: Composer.Trigger) -> None:
        self.triggers.append((event.kind, event.query))

    def action_grab_ctrl_c(self) -> None:
        self.ctrl_c_reached = True


class ComposerBehavior(PilotTestCase):
    async def test_enter_envia_y_no_inserta_salto(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await _wait_until(pilot, lambda: composer.has_focus)
            await pilot.press(*"hola")
            await pilot.press("enter")
            await _wait_until(pilot, lambda: app.submitted == ["hola"])
            self.assertEqual(composer.text, "")
            await _wait_until(pilot, lambda: composer.size.height == 1)

    async def test_enter_con_texto_vacio_no_envia(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(app.submitted, [])

    async def test_ctrl_j_y_alt_enter_insertan_salto(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await pilot.press(*"a")
            await pilot.press("ctrl+j")
            await pilot.press(*"b")
            await pilot.press("alt+enter")
            await pilot.press(*"c")
            await _wait_until(pilot, lambda: composer.text == "a\nb\nc")
            self.assertEqual(app.submitted, [])
            await _wait_until(pilot, lambda: composer.size.height == 3)

    async def test_altura_crece_de_1_a_6_filas(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await _wait_until(pilot, lambda: composer.size.height == 1)
            for _ in range(7):
                await pilot.press("ctrl+j")
            await _wait_until(pilot, lambda: composer.size.height == 6)
            await pilot.press("ctrl+j")
            await pilot.pause(0.05)
            self.assertEqual(composer.size.height, 6)  # tope: no crece mas

    async def test_historial_con_arriba_y_abajo(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            for texto in ("uno", "dos"):
                await pilot.press(*texto)
                await pilot.press("enter")
            await _wait_until(pilot, lambda: composer.input_history == ("uno", "dos"))
            await pilot.press("up")
            await _wait_until(pilot, lambda: composer.text == "dos")
            await pilot.press("up")
            await _wait_until(pilot, lambda: composer.text == "uno")
            await pilot.press("down")
            await _wait_until(pilot, lambda: composer.text == "dos")
            await pilot.press("down")
            await _wait_until(pilot, lambda: composer.text == "")

    async def test_historial_guarda_borrador_y_sin_duplicados(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await pilot.press(*"uno")
            await pilot.press("enter")
            await pilot.press(*"dos")
            await pilot.press("enter")
            await pilot.press(*"borrador")
            await pilot.press("up")
            await _wait_until(pilot, lambda: composer.text == "dos")
            await pilot.press("down")
            await _wait_until(pilot, lambda: composer.text == "borrador")
            # El borrador restaurado se envia tal cual (forma parte del historial).
            await pilot.press("enter")
            await _wait_until(pilot, lambda: composer.input_history == ("uno", "dos", "borrador"))
            # Duplicado consecutivo: enviar lo mismo dos veces repite solo una.
            await pilot.press(*"dos")
            await pilot.press("enter")
            await _wait_until(pilot, lambda: composer.input_history == ("uno", "dos", "borrador", "dos"))
            await pilot.press(*"dos")
            await pilot.press("enter")
            await _wait_until(pilot, lambda: composer.input_history == ("uno", "dos", "borrador", "dos"))

    def test_historial_tope_de_100(self) -> None:
        composer = Composer()
        for numero in range(105):
            composer._push_history(f"entrada {numero}")
        self.assertEqual(len(composer.input_history), 100)
        self.assertEqual(composer.input_history[0], "entrada 5")
        self.assertEqual(composer.input_history[-1], "entrada 104")

    async def test_trigger_de_arroba_y_barra(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await pilot.press(*"hola @car")
            await _wait_until(pilot, lambda: ("file", "car") in app.triggers)
            await pilot.press("space")
            await pilot.press(*"/mi")
            await _wait_until(pilot, lambda: ("command", "mi") in app.triggers)
            self.assertIn(("file", ""), app.triggers)
            self.assertIn(("command", ""), app.triggers)
            # El espacio cerro la palabra: no quedan triggers activos repetidos.
            self.assertEqual(app.triggers.count(("file", "car")), 1)

    async def test_placeholder_sin_foco_y_sin_texto(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            await _wait_until(pilot, lambda: composer.size.height == 1)
            self.assertIn("Escribe tu objetivo", composer.render_line(0).text)
            composer.focus()
            await _wait_until(pilot, lambda: composer.has_focus)
            await pilot.pause()
            self.assertNotIn("Escribe tu objetivo", composer.render_line(0).text)

    async def test_ctrl_c_sin_seleccion_sube_a_la_app(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await _wait_until(pilot, lambda: composer.has_focus)
            await pilot.press("ctrl+c")
            await _wait_until(pilot, lambda: app.ctrl_c_reached)
            # Con seleccion, Ctrl+C copia y NO sube a la app.
            await pilot.press(*"hola")
            await pilot.press("shift+home")
            await pilot.pause()
            app.ctrl_c_reached = False
            await pilot.press("ctrl+c")
            await pilot.pause(0.1)
            self.assertFalse(app.ctrl_c_reached)

    async def test_paste_multilinea_inserta_sin_enviar(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await _wait_until(pilot, lambda: composer.has_focus)
            app.post_message(events.Paste("linea 1\nlinea 2\nlinea 3"))
            await _wait_until(pilot, lambda: composer.text == "linea 1\nlinea 2\nlinea 3")
            self.assertEqual(app.submitted, [])
            await _wait_until(pilot, lambda: composer.size.height == 3)

    async def test_barrido_80x24_y_60x20(self) -> None:
        app = _ComposerApp()
        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            composer.focus()
            await pilot.press(*"estrech")
            await pilot.resize_terminal(80, 24)
            await _wait_until(pilot, lambda: app.size.width == 80)
            await pilot.press(*"o")
            await _wait_until(pilot, lambda: composer.text == "estrecho")
            await pilot.resize_terminal(60, 20)
            await _wait_until(pilot, lambda: app.size.width == 60)
            await _wait_until(pilot, lambda: composer.size.height == 1)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: app.submitted == ["estrecho"])


class KitContrastProbe(PilotTestCase):
    """Sonda AA del Composer montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_composer_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _ComposerApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            composer = app.query_one(Composer)
            await _wait_until(pilot, lambda: composer.size.height == 1)
            capture("composer-placeholder", composer)
            composer.text = "Texto de prueba del compositor"
            await _wait_until(pilot, lambda: composer.size.height == 1)
            capture("composer-texto", composer)
            composer.text = "linea 1\nlinea 2\nlinea 3"
            await _wait_until(pilot, lambda: composer.size.height == 3)
            capture("composer-multilinea", composer)
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                capture(f"composer-{size[0]}", composer)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_composer", "-k", "KitContrastProbe"],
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


def test_composer_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
