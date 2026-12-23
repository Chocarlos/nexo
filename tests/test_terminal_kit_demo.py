"""Demo de composicion del kit S5 (tests solamente; sin cablear pantallas).

Monta juntos Composer, ChipBar, CompletionPopup, ToolRow, Banner y KeyHints
en la disposicion del Chat de la spec para validar que componen: foco,
mensajes cruzados (Trigger del compositor alimenta al popup), barrido
120x36/80x24/60x20 y AA en ambos temas. Con ``NEXO_KIT_EVIDENCE=<dir>`` la
propia sonda exporta capturas SVG (``app.export_screenshot``) en el tema
activo, para dejarlas en ``internal/informes/evidencias/<fecha>-tui-s5/``.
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
from textual.containers import Vertical
from textual.geometry import Region

from nexo.terminal.theme.styles import APP_CSS
from nexo.terminal.widgets.banner import Banner, BannerAction
from nexo.terminal.widgets.chip_bar import Chip, ChipBar
from nexo.terminal.widgets.completion_popup import CompletionItem, CompletionPopup
from nexo.terminal.widgets.composer import Composer
from nexo.terminal.widgets.key_hints import KeyHint, KeyHints
from nexo.terminal.widgets.tool_row import ToolRow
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


def _rendered_text(widget: Any) -> str:
    """Texto plano visible del widget (por sus strips renderizados)."""
    region = Region(0, 0, widget.region.width, max(widget.region.height, 1))
    return "\n".join("".join(segment.text for segment in strip.simplify()) for strip in widget.render_lines(region))


class _DemoApp(App[None]):
    """Composicion del kit tal y como la consumira la pantalla de Chat."""

    CSS = APP_CSS + "\n    #stack { height: 1fr; }\n    #bottom { dock: bottom; }\n    "

    def __init__(self) -> None:
        super().__init__()
        self.triggers: list[tuple[str, str]] = []
        self.accepted: list[str] = []
        self.banner_actions: list[str] = []

    def compose(self) -> Any:
        with Vertical(id="stack"):
            yield ToolRow(
                "bad",
                "Ejecutar pytest",
                "-q tests/test_auth.py",
                "1 fallo",
                12.8,
                detail=["FAILED tests/test_auth.py::test_login - AssertionError"],
                id="tool",
            )
            yield Banner(
                "warn",
                "Editar nexo/auth.py · riesgo medio · +1 −1",
                actions=[
                    BannerAction("a", "Aprobar", "approve"),
                    BannerAction("r", "Rechazar", "reject", danger=True),
                    BannerAction("d", "Diff", "diff"),
                ],
                counter="1 de 2",
                id="banner",
            )
        with Vertical(id="bottom"):
            yield ChipBar(
                [
                    Chip("model", "qwen2.5:7b", "qwen"),
                    Chip("effort", "esfuerzo medio", "medio"),
                    Chip("mode", "modo conversacion", "charla"),
                    Chip("perms", "permisos pedir", "pedir"),
                    Chip("net", "red solo local", "local", state="alert"),
                    Chip("context", "contexto 34%", "ctx 34%"),
                ],
                id="chips",
            )
            yield Composer(id="composer")
            yield CompletionPopup(
                "command",
                [
                    CompletionItem("/attach", hint="Adjuntar un archivo"),
                    CompletionItem("/model", hint="Elegir modelo"),
                    CompletionItem("/new", hint="Conversacion nueva"),
                ],
                id="popup",
            )
            yield KeyHints(
                [
                    KeyHint("Esc", "Detener", "Stop", priority=5),
                    KeyHint("Ctrl+K", "Comandos", priority=4),
                    KeyHint("Ctrl+O", "Conversaciones", "Conv.", priority=3),
                    KeyHint("F1", "Ayuda", priority=0),
                ],
                "● runtime listo",
                id="hints",
            )

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        event.stop()

    def on_composer_trigger(self, event: Composer.Trigger) -> None:
        self.triggers.append((event.kind, event.query))
        popup = self.query_one(CompletionPopup)
        popup.set_query(event.query)
        event.stop()

    def on_completion_popup_accepted(self, event: CompletionPopup.Accepted) -> None:
        self.accepted.append(event.item.value)
        event.stop()

    def on_completion_popup_dismissed(self, event: CompletionPopup.Dismissed) -> None:
        event.stop()

    def on_banner_action_triggered(self, event: Banner.ActionTriggered) -> None:
        self.banner_actions.append(event.identifier)
        event.stop()


class DemoComposition(PilotTestCase):
    async def test_los_seis_componentes_componen(self) -> None:
        app = _DemoApp()
        async with app.run_test(size=(120, 36)) as pilot:
            chips = app.query_one(ChipBar)
            composer = app.query_one(Composer)
            popup = app.query_one(CompletionPopup)
            banner = app.query_one(Banner)
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: "Editar nexo/auth.py" in _rendered_text(banner))
            self.assertIn("qwen2.5:7b", _rendered_text(chips))
            self.assertIn("● runtime listo", _rendered_text(hints))
            self.assertIn("/attach", _rendered_text(popup))
            # Flujo cruzado: teclear "/" en el compositor alimenta al popup.
            composer.focus()
            await _wait_until(pilot, lambda: composer.has_focus)
            await pilot.press("slash", "a")
            await _wait_until(pilot, lambda: ("command", "a") == app.triggers[-1])
            await _wait_until(pilot, lambda: "/attach" in _rendered_text(popup))
            # El popup acepta y el banner sigue accionable con foco.
            popup.focus()
            await _wait_until(pilot, lambda: popup.has_focus)
            await pilot.press("enter")
            await _wait_until(pilot, lambda: "/attach" in app.accepted)
            banner.focus()
            await _wait_until(pilot, lambda: banner.has_focus)
            await pilot.press("a")
            await _wait_until(pilot, lambda: "approve" in app.banner_actions)
            # Barrido de anchos: todos siguen renderizando algo.
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause(0.1)
                self.assertIn("ctx 34%", _rendered_text(chips))  # etiqueta corta visible
                self.assertIn("▲", _rendered_text(banner))
                if size[0] == 80:
                    self.assertIn("runtime listo", _rendered_text(hints))
                else:
                    # A 60 el estado se repliega al punto de salud (spec 80x24).
                    self.assertIn("●", _rendered_text(hints))


class KitContrastProbe(PilotTestCase):
    """Sonda AA de la composicion montada; exporta SVG con NEXO_KIT_EVIDENCE."""

    async def test_mounted_demo_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _DemoApp()
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        evidence = os.environ.get("NEXO_KIT_EVIDENCE", "")
        theme = os.environ.get("NEXO_THEME", "dark")
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            tool = app.query_one(ToolRow)
            chips = app.query_one(ChipBar)
            popup = app.query_one(CompletionPopup)
            hints = app.query_one(KeyHints)
            await _wait_until(pilot, lambda: any(measure(banner)))
            for label, widget in (
                ("demo-toolrow", tool),
                ("demo-banner", banner),
                ("demo-chips", chips),
                ("demo-popup", popup),
                ("demo-hints", hints),
            ):
                capture(label, widget)
            tool.toggle_detail()
            await _wait_until(pilot, lambda: tool.expanded)
            capture("demo-toolrow-detalle", tool)
            if evidence:
                Path(evidence).mkdir(parents=True, exist_ok=True)
                Path(evidence, f"demo-{theme}.svg").write_text(app.export_screenshot(), encoding="utf-8")
            banner.set_level("error")
            banner.set_title("Fallo el turno del asistente")
            banner.set_body("El proveedor local rechazo la conexion.")
            await _wait_until(pilot, lambda: "Fallo el turno" in _rendered_text(banner))
            capture("demo-banner-error", banner)
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                capture(f"demo-banner-{size[0]}", banner)
                capture(f"demo-chips-{size[0]}", chips)
                capture(f"demo-hints-{size[0]}", hints)
            if evidence:
                Path(evidence, f"demo-{theme}-estrecho.svg").write_text(app.export_screenshot(), encoding="utf-8")
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": theme, "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_demo", "-k", "KitContrastProbe"],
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


def test_demo_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
