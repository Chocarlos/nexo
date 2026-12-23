"""Prueba de contraste AA por control nativo con el tema (F2, NEXO-7d6.3).

Monta Input, TextArea, Tabs, Select (con overlay abierto), RadioSet, Switch
y Checkbox con el CSS real de la cara, mide AA sobre estilos resueltos en
cada estado (foco, seleccion, on/off, overlay, pestaña activa) y verifica
que Switch y Checkbox usen los tokens del tema (accent/verde) y no los
defaults de Textual. Scrollbar vertical del contenedor incluida.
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
from rich.color import Color
from textual.app import App
from textual.containers import VerticalScroll
from textual.widgets import Checkbox, Input, RadioButton, RadioSet, Select, Switch, Tabs, TextArea

from nexo.terminal.theme.styles import _FACE_THEME, APP_CSS
from tests.terminal_contrast_utils import contrast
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


class _ControlsApp(App[None]):
    """Todos los controles nativos del kit dentro de un contenedor scrollable."""

    CSS = APP_CSS + "\n    #pane { height: 18; padding: 0 1; }\n    #area { height: 6; }\n    "

    def compose(self) -> Any:
        with VerticalScroll(id="pane"):
            yield Input(placeholder="Escribe tu objetivo...", id="input")
            yield TextArea("linea uno\nlinea dos", id="area")
            yield Tabs(
                "Runtime",
                "Sistema",
                "Config",
                id="tabs",
            )
            yield Select(
                [("Ollama local", "ollama"), ("OpenAI", "openai"), ("Anthropic", "anthropic")],
                id="select",
            )
            with RadioSet(id="radio"):
                yield RadioButton("Automatico", id="rb-auto")
                yield RadioButton("Manual", id="rb-manual")
            yield Switch(id="switch")
            yield Checkbox("Solo lectura", id="check")


def _hex_rgb(value: str) -> tuple[int, ...]:
    color = Color.parse(value)
    return tuple(color.get_truecolor())


def _truecolor(component: Color | None) -> tuple[int, ...]:
    """RGB de un componente de estilo Rich (color/bgcolor pueden ser None)."""
    assert component is not None
    return tuple(component.get_truecolor())


class ControlsTheming(PilotTestCase):
    async def test_switch_y_checkbox_usan_tokens_del_tema(self) -> None:
        app = _ControlsApp()
        async with app.run_test(size=(120, 36)) as pilot:
            switch = app.query_one(Switch)
            check = app.query_one(Checkbox)
            slider_off = switch.get_component_rich_style("switch--slider")
            self.assertEqual(_truecolor(slider_off.color), _hex_rgb(_FACE_THEME.accent))
            switch.focus()
            await _wait_until(pilot, lambda: switch.has_focus)
            await pilot.press("space")
            # La clase -on llega al completar la animacion del slider, no con value.
            await _wait_until(pilot, lambda: switch.has_class("-on"))
            slider_on = switch.get_component_rich_style("switch--slider")
            self.assertEqual(_truecolor(slider_on.color), _hex_rgb(_FACE_THEME.ok))
            check.focus()
            await _wait_until(pilot, lambda: check.has_focus)
            await pilot.press("space")
            await _wait_until(pilot, lambda: check.value)
            button_on = check.get_component_rich_style("toggle--button")
            self.assertEqual(_truecolor(button_on.color), _hex_rgb(_FACE_THEME.ok))
            label_focus = check.get_component_rich_style("toggle--label")
            self.assertEqual(_truecolor(label_focus.bgcolor), _hex_rgb(_FACE_THEME.accw))


class KitControlsContrastProbe(PilotTestCase):
    """Sonda AA de los controles montados; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_controls_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _ControlsApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any, *, required: bool = True) -> None:
            samples = measure(widget)
            for child in widget.walk_children():
                samples.extend(measure(child))
            if required:
                self.assertTrue(samples, f"Sin texto visible: {label}")
            if samples:
                report.setdefault(label, []).extend(samples)
                failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            input_widget = app.query_one(Input)
            area = app.query_one(TextArea)
            tabs = app.query_one(Tabs)
            select = app.query_one(Select)
            radio = app.query_one(RadioSet)
            switch = app.query_one(Switch)
            check = app.query_one(Checkbox)
            await _wait_until(pilot, lambda: any(measure(w) for w in app.query("#pane *")))

            input_widget.focus()
            await _wait_until(pilot, lambda: input_widget.has_focus)
            input_widget.value = "objetivo seleccionado"
            # Input.selection espera Selection (NamedTuple de textual.widgets._input);
            # se construye desde el valor actual para no importar el modulo privado.
            input_widget.selection = type(input_widget.selection)(0, 9)
            await pilot.pause()
            capture("input-foco-seleccion", input_widget)

            area.scroll_visible(animate=False, force=True)
            await pilot.pause()
            area.focus()
            await _wait_until(pilot, lambda: area.has_focus)
            capture("textarea-foco", area)

            tabs.scroll_visible(animate=False, force=True)
            await pilot.pause()
            tabs.focus()
            await _wait_until(pilot, lambda: tabs.has_focus)
            await pilot.press("right")
            await pilot.pause()
            capture("tabs-activo", tabs)

            select.scroll_visible(animate=False, force=True)
            select.focus()
            await _wait_until(pilot, lambda: select.has_focus)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: select.expanded)
            for widget in select.query("SelectCurrent, SelectOverlay"):
                capture("select-overlay", widget)
            await pilot.press("down")
            await pilot.pause()
            capture("select-overlay-resaltado", select.query_one("SelectOverlay"))
            await pilot.press("escape")
            await _wait_until(pilot, lambda: not select.expanded)
            capture("select-cerrado", select)

            radio.scroll_visible(animate=False, force=True)
            radio.focus()
            await _wait_until(pilot, lambda: radio.has_focus)
            await pilot.press("down")
            await pilot.pause()
            capture("radio-seleccion", radio)

            switch.scroll_visible(animate=False, force=True)
            switch.focus()
            await _wait_until(pilot, lambda: switch.has_focus)
            # El knob del Switch son espacios con estilo (no texto): se mide
            # por estilos resueltos, igual que la scrollbar (umbral glifo 3.0).
            for state_label, turn_on in (("off-foco", False), ("on-foco", True), ("on-reposo", True)):
                if turn_on and not switch.value:
                    await pilot.press("space")
                    await _wait_until(pilot, lambda: switch.has_class("-on"))
                if not turn_on and switch.value:
                    await pilot.press("space")
                    await _wait_until(pilot, lambda: not switch.has_class("-on"))
                if state_label == "on-reposo":
                    switch.blur()
                    await pilot.pause()
                slider = switch.get_component_rich_style("switch--slider")
                foreground = _truecolor(slider.color)
                background = _truecolor(slider.bgcolor)
                sample: dict[str, Any] = {
                    "ratio": contrast(foreground, background),
                    "threshold": 3.0,
                    "fg": foreground,
                    "bg": background,
                    "text": f"switch-{state_label}",
                }
                report[f"switch-slider-{state_label}"] = [sample]
                failures.extend([("switch-slider-" + state_label, sample)] if sample["ratio"] < 3.0 else [])

            check.scroll_visible(animate=False, force=True)
            check.focus()
            await _wait_until(pilot, lambda: check.has_focus)
            await pilot.press("space")
            await _wait_until(pilot, lambda: check.value)
            capture("check-on-foco", check)
            check.blur()
            await pilot.pause()
            capture("check-on-reposo", check)

            pane = app.query_one("#pane")
            self.assertTrue(pane.show_vertical_scrollbar)
            for state in ("", "_hover", "_active"):
                foreground = getattr(pane.styles, "scrollbar_color" + state).rgb
                background = getattr(pane.styles, "scrollbar_background" + state).rgb
                report["scrollbar" + state] = [
                    {
                        "ratio": contrast(foreground, background),
                        "threshold": 3.0,
                        "fg": foreground,
                        "bg": background,
                        "text": "scrollbar",
                    }
                ]
                failures.extend(
                    [(f"scrollbar{state}", report["scrollbar" + state][0])]
                    if report["scrollbar" + state][0]["ratio"] < 3.0
                    else []
                )
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_controls", "-k", "KitControlsContrastProbe"],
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


def test_controles_cumplen_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
