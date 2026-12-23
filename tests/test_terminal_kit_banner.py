"""Pruebas Pilot del Banner del kit (F2/F3, tui-preview-spec seccion 4).

Banner fijo con niveles info/warn/error, acciones por teclado SOLO con foco
en el banner, clic sobre acciones, contador derecho, Esc solo si es
descartable, altura acotada a tres filas, texto hostil inerte y barrido
120x36/80x24/60x20, con sonda AA sobre estilos resueltos en ambos temas.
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
from textual.widgets import Input

from nexo.terminal.theme.styles import APP_CSS
from nexo.terminal.widgets.banner import Banner, BannerAction
from tests.textual_pilot_utils import PilotTestCase

REPO_ROOT = Path(__file__).resolve().parents[1]

_ACCIONES = [
    BannerAction("a", "Aprobar", "approve"),
    BannerAction("r", "Rechazar", "reject", danger=True),
    BannerAction("d", "Diff", "diff"),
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


def _content_lines(widget: Any) -> list[str]:
    """Filas de contenido del banner (sin la linea del ``border-top``)."""
    return [
        line
        for line in _rendered_text(widget).splitlines()
        if not all(char.isspace() or "\u2500" <= char <= "\u259f" for char in line)
    ]


class _BannerApp(App[None]):
    """App minima del kit: SOLO el banner (y un Input para robarle el foco)."""

    CSS = APP_CSS

    def __init__(self, **kwargs: Any) -> None:
        super().__init__()
        self._kwargs = kwargs
        self.triggered: list[str] = []
        self.dismissed = 0

    def compose(self) -> Any:
        yield Banner(id="banner", **self._kwargs)
        yield Input(id="distractor")

    def on_banner_action_triggered(self, event: Banner.ActionTriggered) -> None:
        self.triggered.append(event.identifier)

    def on_banner_dismissed(self, event: Banner.Dismissed) -> None:
        self.dismissed += 1


class BannerBehavior(PilotTestCase):
    async def test_titulo_cuerpo_acciones_y_contador(self) -> None:
        app = _BannerApp(
            level="warn",
            title="Editar nexo/auth.py · riesgo medio · +1 −1",
            body="La aprobacion estricta pide reteclear el token.",
            actions=_ACCIONES,
            counter="1 de 2",
        )
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: "Editar nexo/auth.py" in _rendered_text(banner))
            rendered = _rendered_text(banner)
            self.assertIn("▲", rendered)
            self.assertIn("1 de 2", rendered)
            self.assertIn("[a Aprobar]", rendered)
            self.assertIn("[r Rechazar]", rendered)
            self.assertIn("token", rendered)
            self.assertLessEqual(len(_content_lines(banner)), 3)

    async def test_teclas_de_accion_solo_con_foco(self) -> None:
        app = _BannerApp(level="warn", title="git push origin pruebas", actions=_ACCIONES)
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: "git push" in _rendered_text(banner))
            app.query_one(Input).focus()  # el foco en otro control: sin poder de accion
            await _wait_until(pilot, lambda: app.query_one(Input).has_focus)
            await pilot.press("a")  # escribe "a" en el Input, no aprueba nada
            await pilot.pause()
            self.assertEqual(app.triggered, [])
            banner.focus()
            await _wait_until(pilot, lambda: banner.has_focus)
            await pilot.press("a")
            await _wait_until(pilot, lambda: "approve" in app.triggered)
            await pilot.press("d")
            await _wait_until(pilot, lambda: "diff" in app.triggered)
            await pilot.press("x")  # tecla sin accion: burbujea, no rompe
            await pilot.pause()
            self.assertEqual(sorted(app.triggered), ["approve", "diff"])

    async def test_esc_solo_si_es_descartable(self) -> None:
        app = _BannerApp(level="error", title="Fallo el turno", actions=_ACCIONES)
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: "Fallo" in _rendered_text(banner))
            banner.focus()
            await _wait_until(pilot, lambda: banner.has_focus)
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(app.dismissed, 0)  # una aprobacion no se descarta sola
        aviso = _BannerApp(level="info", title="Actualizacion disponible", dismissible=True)
        async with aviso.run_test(size=(120, 36)) as pilot:
            banner = aviso.query_one(Banner)
            await _wait_until(pilot, lambda: "Actualizacion" in _rendered_text(banner))
            banner.focus()
            await _wait_until(pilot, lambda: banner.has_focus)
            await pilot.press("escape")
            await _wait_until(pilot, lambda: aviso.dismissed == 1)

    async def test_clic_dispara_la_accion(self) -> None:
        for body in ("", "Revisa los cambios antes de decidir"):
            app = _BannerApp(
                level="warn", title="Editar nexo/auth.py (cambios pendientes)", body=body, actions=_ACCIONES
            )
            async with app.run_test(size=(120, 36)) as pilot:
                banner = app.query_one(Banner)
                await _wait_until(pilot, lambda banner=banner: "Rechazar" in _rendered_text(banner))
                lines = _rendered_text(banner).splitlines()
                row, line = next((i, line) for i, line in enumerate(lines) if "Rechazar" in line)
                column = line.index("Rechazar")
                await pilot.click(Banner, offset=(column, row - 1))
                await pilot.pause()
                self.assertEqual(app.triggered, [], "Solo la fila visible de acciones admite clics")
                await pilot.click(Banner, offset=(column, row))
                await _wait_until(pilot, lambda app=app: app.triggered == ["reject"])

    async def test_altura_acotada_y_recorte_por_ancho(self) -> None:
        app = _BannerApp(
            level="warn",
            title="t" * 150,
            body="b" * 150,
            actions=_ACCIONES + [BannerAction("f3", "Bandeja", "inbox")],
            counter="1 de 2",
        )
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: "…" in _rendered_text(banner))
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause(0.1)
                lines = _content_lines(banner)
                self.assertLessEqual(len(lines), 3, size)  # nunca crece de 3
                self.assertLessEqual(max(len(line) for line in lines), size[0], size)
                self.assertIn("[a Aprobar]", _rendered_text(banner))  # la accion vive
            # El foco sigue accionable tras el recorte
            banner.focus()
            await _wait_until(pilot, lambda: banner.has_focus)
            await pilot.press("a")
            await _wait_until(pilot, lambda: "approve" in app.triggered)

    async def test_texto_hostil_inerte(self) -> None:
        app = _BannerApp(
            level="warn",
            title="[bold]pwn[/bold]\x9b0m\x1b]50;t\x07",
            body="\x1b[31m rojo inyectado\r\nsegunda",
            actions=[BannerAction("a", "Apro[bar]bar", "approve")],
        )
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: "pwn" in _rendered_text(banner))
            rendered = _rendered_text(banner)
            self.assertIn("[bold]pwn[/bold]", rendered)
            self.assertIn("Apro[bar]bar", rendered)
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\x9b", rendered)
            self.assertLessEqual(len(_content_lines(banner)), 3)

    async def test_setters_y_trigger_programatico(self) -> None:
        app = _BannerApp(level="info", title="Cargando")
        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: "Cargando" in _rendered_text(banner))
            banner.set_title("Listo")
            banner.set_body("Sincronizado hace 2 min")
            banner.set_actions([BannerAction("k", "Abrir", "open")])
            banner.set_counter("3 de 5")
            await _wait_until(pilot, lambda: "Sincronizado" in _rendered_text(banner))
            rendered = _rendered_text(banner)
            self.assertIn("Listo", rendered)
            self.assertIn("[k Abrir]", rendered)
            self.assertIn("3 de 5", rendered)
            banner.trigger("open")
            await _wait_until(pilot, lambda: "open" in app.triggered)
            banner.trigger("inexistente")
            await pilot.pause()
            self.assertEqual(app.triggered, ["open"])


class KitContrastProbe(PilotTestCase):
    """Sonda AA del Banner montado; imprime KIT_REPORT para el fixture por tema."""

    async def test_mounted_banner_aa(self) -> None:
        from tests.terminal_contrast_utils import measure

        app = _BannerApp(
            level="warn",
            title="Editar nexo/auth.py · riesgo medio · +1 −1",
            body="Publica 3 commits de la rama pruebas en el remoto origin.",
            actions=_ACCIONES,
            counter="1 de 2",
        )
        report: dict[str, list[dict[str, Any]]] = {}
        failures: list[tuple[str, dict[str, Any]]] = []

        def capture(label: str, widget: Any) -> None:
            samples = measure(widget)
            self.assertTrue(samples, f"Sin texto visible: {label}")
            report.setdefault(label, []).extend(samples)
            failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])

        async with app.run_test(size=(120, 36)) as pilot:
            banner = app.query_one(Banner)
            await _wait_until(pilot, lambda: any(measure(banner)))
            capture("banner-warn", banner)
            banner.focus()
            await _wait_until(pilot, lambda: banner.has_focus)
            await pilot.pause()
            capture("banner-warn-foco", banner)
            banner.set_level("error")
            banner.set_title("Fallo el turno del asistente")
            banner.set_body("")
            banner.set_actions([])
            banner.set_counter("")
            await _wait_until(pilot, lambda: "Fallo" in _rendered_text(banner))
            capture("banner-error", banner)
            banner.set_level("info")
            await pilot.pause()
            capture("banner-info", banner)
            banner.set_level("warn")
            for size in ((80, 24), (60, 20)):
                await pilot.resize_terminal(*size)
                await _wait_until(pilot, lambda size=size: app.size.width == size[0])
                await pilot.pause()
                capture(f"banner-{size[0]}", banner)
        self.assertFalse(failures, failures)
        print("KIT_REPORT=" + json.dumps({"theme": os.environ.get("NEXO_THEME"), "samples": report}))


@pytest.fixture(scope="module", params=("dark", "light"))
def mounted_report(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Ejecuta la sonda en proceso limpio por tema (NEXO_THEME se lee al importar)."""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_kit_banner", "-k", "KitContrastProbe"],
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


def test_banner_cumple_aa_en_ambos_temas(mounted_report: dict[str, Any]) -> None:
    failures: list[tuple[str, dict[str, Any]]] = []
    for label, samples in mounted_report["samples"].items():
        minimum = min(sample["ratio"] for sample in samples)
        print(f"{mounted_report['theme']} {label}: {minimum:.2f}:1")
        failures.extend((label, sample) for sample in samples if sample["ratio"] < sample["threshold"])
    assert not failures, failures


if __name__ == "__main__":
    import unittest

    unittest.main()
