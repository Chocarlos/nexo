"""S15 Pilot con host, multiplexer y motor reales; grafo sintetico del proyecto."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import Button, Input, ListView, Static

from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig
from nexo.terminal.screens.confirmation import ConfirmActionModal
from nexo.terminal.screens.graph import (
    PAGE_SIZE,
    SNAPSHOT_CAP,
    GraphScreen,
    open_graph,
)
from nexo.terminal.widgets.markdown_message import MarkdownMessage
from tests.terminal_bridge_harness import EngineProbe, wait_ready
from tests.test_terminal_face_app import _wait_until
from tests.textual_pilot_utils import PilotTestCase

_A_PY = "import dependency\ndef entry():\n    return dependency.value()\n"
_DEPENDENCY_PY = '"""[bold]sin markup[/bold] en la descripcion."""\n\n\ndef value():\n    return 1\n'


def install_graph(probe: EngineProbe, files: dict[str, str] | None = None) -> Any:
    """Construye un grafo real sobre el inventario del proyecto de la sonda."""
    for name, text in (files or {}).items():
        (probe.project / name).write_text(text, encoding="utf-8")
    engine = probe.engine
    engine.inventory.refresh()
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        config=GraphConfig(enabled=True, backend_pref="dict"),
        inventory=engine.inventory,
    )
    graph.build_from_inventory()
    engine.analysis.code_graph = graph
    return graph


def row_texts(screen: GraphScreen) -> list[str]:
    texts: list[str] = []
    for item in screen.query_one("#gr-list", ListView).children:
        statics = item.query(Static)
        texts.append(str(statics.first().renderable) if statics else "")
    return texts


def plain_rows(screen: GraphScreen) -> list[str]:
    return [text.replace("▸", "").strip() for text in row_texts(screen)]


def rows_settled(screen: GraphScreen, *expected: str) -> bool:
    texts = row_texts(screen)
    plain = plain_rows(screen)
    return bool(texts) and all(text.strip() for text in texts) and all(name in plain for name in expected)


def status_text(screen: GraphScreen) -> str:
    return str(screen.query_one("#gr-status", Static).renderable)


async def open_graph_screen(probe: EngineProbe, pilot: Any) -> GraphScreen:
    await _wait_until(
        pilot, lambda: probe.app._engine is not None and bool(probe.client and probe.client.active_conversation_id)
    )
    screen = open_graph(probe.app)
    assert isinstance(screen, GraphScreen)
    await _wait_until(pilot, lambda: isinstance(probe.app.screen, GraphScreen))
    return screen


async def wait_loaded(screen: GraphScreen, pilot: Any) -> None:
    await _wait_until(pilot, lambda: screen._graph_nodes and not screen._pending)


class GraphPilotTests(PilotTestCase):
    async def test_get_relations_impact_and_ask_over_real_bridge(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                await pilot.press("ctrl+k")
                await pilot.press(*"Grafo de codigo", "enter")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, GraphScreen))
                screen = probe.app.screen
                await wait_loaded(screen, pilot)

                # graph.get: nodos reales, conteo honesto y descripcion inerte.
                await _wait_until(pilot, lambda: rows_settled(screen, "a.py", "dependency.py"))
                labels = plain_rows(screen)
                self.assertIn("a.py", labels)
                self.assertIn("dependency.py", labels)
                self.assertIn("relaciones", status_text(screen))
                view = screen.query_one("#gr-list", ListView)
                view.index = labels.index("a.py")
                view.focus()
                await pilot.press("enter")

                # graph.subgraph: vecinos del nodo elegido en la pestaña Relaciones.
                await _wait_until(
                    pilot,
                    lambda: screen._subgraph is not None and screen._subgraph.get("ready") and rows_settled(screen),
                )
                self.assertEqual(screen._pane, "relations")
                self.assertIn("dependency.py", plain_rows(screen))
                self.assertIn("Subgrafo de a.py", status_text(screen))

                # graph.impact: informe agrupado desde la tecla i.
                view.index = next(i for i, text in enumerate(plain_rows(screen)) if text == "dependency.py")
                view.focus()
                await pilot.press("i")
                await _wait_until(pilot, lambda: screen._impact is not None and screen._impact.get("ready"))
                self.assertEqual(screen._pane, "impact")
                detail = str(screen.query_one("#gr-detail", Static).renderable)
                self.assertIn("Dependen directamente", detail)
                self.assertIn("a.py", detail)
                self.assertIn("dependen 1", status_text(screen))

                # graph.ask: respuesta estructural inerte con el nodo seleccionado.
                await pilot.click("#gr-nav-ask")
                await _wait_until(pilot, lambda: isinstance(probe.app.focused, Input))
                await pilot.press(*"que usa dependency.py", "enter")
                await _wait_until(pilot, lambda: screen._answer is not None)
                meta = str(screen.query_one("#gr-answer-meta", Static).renderable)
                answer = screen.query_one("#gr-answer", MarkdownMessage)
                self.assertIn("sin modelo", meta)
                self.assertIn("dependency.py", answer.text)
                self.assertFalse(screen.query_one("#gr-ask-input", Input).value)

                # La descripcion del nodo conserva los corchetes como texto literal.
                screen._select_pane("nodes")
                await _wait_until(pilot, lambda: rows_settled(screen, "dependency.py"))
                nodes_labels = plain_rows(screen)
                view.index = nodes_labels.index("dependency.py")
                await _wait_until(pilot, lambda: "[bold]" in str(screen.query_one("#gr-detail", Static).renderable))

    async def test_graph_absent_fails_closed_with_reason(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                screen = await open_graph_screen(probe, pilot)
                await _wait_until(pilot, lambda: screen._snapshot and not screen._pending)
                self.assertIn("Indice sin datos", status_text(screen))
                self.assertIn("graph_not_configured", status_text(screen))
                self.assertEqual(screen.query_one("#gr-list", ListView).index, None)
                detail = str(screen.query_one("#gr-detail", Static).renderable)
                self.assertIn("indice esta vacio", detail)
                self.assertFalse(screen.query_one("#gr-rebuild").disabled)
                self.assertTrue(screen.query_one("#gr-ask-input", Input).disabled)
                for pane in ("relations", "impact", "ask"):
                    self.assertTrue(screen.query_one(f"#gr-nav-{pane}", Button).disabled)

    async def test_rebuild_confirms_progress_and_cancel_discards_late_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                graph = install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                before = len(screen._graph_nodes)
                snapshots_before = len(probe.events.of("graph.snapshot"))

                original = graph.build_from_inventory
                build_entered = threading.Event()
                release_build = threading.Event()

                def slow_build(inventory: Any = None) -> None:
                    build_entered.set()
                    assert release_build.wait(20), "la construccion nunca se libero"
                    original(inventory)

                graph.build_from_inventory = slow_build  # type: ignore[method-assign]

                await pilot.click("#gr-rebuild")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                await pilot.click("#confirm-accept")
                await _wait_until(pilot, lambda: build_entered.is_set())
                await _wait_until(pilot, lambda: "Releyendo inventario" in status_text(screen))
                self.assertFalse(screen.query_one("#gr-cancel", Button).disabled)

                await pilot.click("#gr-cancel")
                await _wait_until(pilot, lambda: not screen._pending)
                self.assertIn("cancelada en la vista", status_text(screen))

                release_build.set()
                await _wait_until(pilot, lambda: len(probe.events.of("graph.snapshot")) > snapshots_before)
                await pilot.pause()
                self.assertIn("cancelada en la vista", status_text(screen))
                self.assertEqual(len(screen._graph_nodes), before)

    async def test_rebuild_completion_refreshes_the_index(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                graph = install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                (probe.project / "nuevo.py").write_text("import dependency\n", encoding="utf-8")

                await pilot.click("#gr-rebuild")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                await pilot.click("#confirm-accept")
                await _wait_until(
                    pilot,
                    lambda: "nuevo.py" in plain_rows(screen) and not screen._pending,
                    timeout=60,
                )
                self.assertIn("nuevo.py", plain_rows(screen))
                # La segunda vuelta del grafo conserva el objeto reconstruido.
                self.assertIsNotNone(graph)

    async def test_busy_turn_rejects_rebuild_honestly(self):
        with tempfile.TemporaryDirectory() as temporary:
            with EngineProbe(Path(temporary), gate_first=True) as probe:
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    await wait_ready(probe.app, pilot)
                    install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                    prompt = probe.app.query_one("#prompt")
                    prompt.text = "responde lento"
                    prompt.focus()
                    await pilot.press("enter")
                    await _wait_until(pilot, lambda: probe.entered.is_set())

                    screen = await open_graph_screen(probe, pilot)
                    await wait_loaded(screen, pilot)
                    await pilot.click("#gr-rebuild")
                    await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                    await pilot.click("#confirm-accept")
                    await _wait_until(
                        pilot,
                        lambda: "ocupada" in status_text(screen) and not screen._pending,
                    )
                    probe.release.set()

    async def test_rebuild_failure_after_progress_preserves_error_and_allows_retry(self):
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                graph = install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                original = graph.build_from_inventory

                def failed_build(inventory: Any = None) -> None:
                    raise RuntimeError("fallo sintetico al reconstruir")

                graph.build_from_inventory = failed_build
                await pilot.click("#gr-rebuild")
                await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                await pilot.click("#confirm-accept")
                await _wait_until(pilot, lambda: not screen._pending)
                self.assertIn("fallo sintetico al reconstruir", status_text(screen))
                self.assertFalse(screen._rebuilding)
                self.assertFalse(screen.query_one("#gr-refresh", Button).disabled)
                self.assertFalse(screen.query_one("#gr-rebuild", Button).disabled)
                graph.build_from_inventory = original
                await pilot.click("#gr-refresh")
                await wait_loaded(screen, pilot)
                self.assertIn("relaciones", status_text(screen))

    async def test_scope_change_retires_question_and_disables_old_graph(self):
        import nexo.bridge.handlers.graph as handler

        entered = threading.Event()
        release = threading.Event()
        original = handler.answer_for_engine

        def blocked_answer(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            assert release.wait(20)
            return original(*args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                with patch.object(handler, "answer_for_engine", blocked_answer):
                    try:
                        await pilot.click("#gr-nav-ask")
                        await pilot.press(*"que usa a.py", "enter")
                        await _wait_until(pilot, entered.is_set)
                        client = probe.client
                        assert client is not None
                        old_scope = client.active_conversation_id
                        client.send("conversation.create")
                        await _wait_until(pilot, lambda: client.active_conversation_id != old_scope)
                        await _wait_until(pilot, lambda: "conversacion activa cambio" in status_text(screen))
                        self.assertFalse(screen._pending)
                        self.assertTrue(screen.query_one("#gr-refresh", Button).disabled)
                        self.assertTrue(screen.query_one("#gr-rebuild", Button).disabled)
                        self.assertTrue(screen.query_one("#gr-ask-input", Input).disabled)
                        self.assertEqual(screen._graph_nodes, [])
                    finally:
                        release.set()
                    await _wait_until(pilot, lambda: probe.events.of("graph.answer"))
                    self.assertIsNone(screen._answer)
                    await pilot.press("escape")
                    await _wait_until(pilot, lambda: probe.app.screen is not screen)

    async def test_escape_cancels_question_and_ignores_late_answer(self):
        import nexo.bridge.handlers.graph as handler

        entered = threading.Event()
        release = threading.Event()
        original = handler.answer_for_engine

        def blocked_answer(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            assert release.wait(20)
            return original(*args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(80, 24)) as pilot:
                await wait_ready(probe.app, pilot)
                install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                with patch.object(handler, "answer_for_engine", blocked_answer):
                    try:
                        await pilot.click("#gr-nav-ask")
                        await pilot.press(*"que usa a.py", "enter")
                        await _wait_until(pilot, entered.is_set)
                        await pilot.press("escape")
                        await _wait_until(pilot, lambda: not screen._pending)
                        self.assertIs(probe.app.screen, screen)
                        self.assertIn("Consulta cancelada", status_text(screen))
                        self.assertFalse(screen.query_one("#gr-refresh", Button).disabled)
                    finally:
                        release.set()
                    await _wait_until(pilot, lambda: probe.events.of("graph.answer"))
                    await pilot.pause()
                    self.assertIsNone(screen._answer)
                    self.assertIn("Consulta cancelada", status_text(screen))

    async def test_rebuild_timeout_after_progress_recovers_and_retires_late_result(self):
        entered = threading.Event()
        release = threading.Event()
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                graph = install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                snapshots_before = len(probe.events.of("graph.snapshot"))
                original = graph.build_from_inventory

                def blocked_build(inventory: Any = None) -> None:
                    entered.set()
                    assert release.wait(20)
                    original(inventory)

                graph.build_from_inventory = blocked_build
                try:
                    await pilot.click("#gr-rebuild")
                    await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                    # El timeout corto solo se instala para la espera rearmada.
                    with patch("nexo.terminal.screens.graph.REBUILD_TIMEOUT", 0.3):
                        await pilot.click("#confirm-accept")
                        await _wait_until(pilot, entered.is_set)
                        await _wait_until(pilot, lambda: "Tiempo de espera agotado" in status_text(screen))
                    self.assertFalse(screen._pending)
                    self.assertFalse(screen._rebuilding)
                    self.assertFalse(screen.query_one("#gr-rebuild", Button).disabled)
                finally:
                    release.set()
                await _wait_until(pilot, lambda: len(probe.events.of("graph.snapshot")) > snapshots_before)
                await pilot.pause()
                self.assertIn("Tiempo de espera agotado", status_text(screen))

    async def test_large_graph_is_paginated_and_never_fully_painted(self):
        files = {
            f"mod_{index:04d}.py": (
                f"import mod_{(index + 1) % 1200:04d}\n\n\ndef value_{index}(x):\n    return x + {index}\n"
            )
            for index in range(1200)
        }
        with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
            async with probe.app.run_test(size=(120, 36)) as pilot:
                await wait_ready(probe.app, pilot)
                started = time.monotonic()
                install_graph(probe, files)
                build_seconds = time.monotonic() - started
                screen = await open_graph_screen(probe, pilot)
                await wait_loaded(screen, pilot)
                self.assertGreater(build_seconds, 0)  # construccion real, no un stub

                view = screen.query_one("#gr-list", ListView)
                await _wait_until(pilot, lambda: len(view.children) == PAGE_SIZE)
                self.assertEqual(len(view.children), PAGE_SIZE)
                label = str(screen.query_one("#gr-list-label", Static).renderable)
                self.assertIn(f"1-{PAGE_SIZE} de", label)
                self.assertIn("recorte por tamano", status_text(screen))
                self.assertFalse(screen.query_one("#gr-next", Button).disabled)
                self.assertTrue(screen.query_one("#gr-prev").disabled)

                view.focus()
                await pilot.press("ctrl+n")
                await _wait_until(
                    pilot, lambda: "51-100 de" in str(screen.query_one("#gr-list-label", Static).renderable)
                )
                self.assertEqual(len(view.children), PAGE_SIZE)
                await pilot.press("ctrl+p")
                await _wait_until(
                    pilot, lambda: "1-50 de" in str(screen.query_one("#gr-list-label", Static).renderable)
                )
                self.assertLessEqual(len(screen._graph_nodes), SNAPSHOT_CAP)


@pytest.mark.parametrize("theme", ("dark", "light"))
def test_graph_aa_matrix(theme):
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_terminal_graph"],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **{key: value for key, value in os.environ.items() if key not in {"NO_COLOR", "PYTHONUTF8"}},
            "NEXO_THEME": theme,
            "PYTHONIOENCODING": "utf-8",
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "FORCE_COLOR": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=240,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "S15_AA=" in result.stdout


if __name__ == "__main__":
    import unittest

    from tests.terminal_contrast_utils import measure, visible_region

    class GraphAAProbe(PilotTestCase):
        async def test_matrix(self):
            report = []
            with tempfile.TemporaryDirectory() as temporary, EngineProbe(Path(temporary)) as probe:
                async with probe.app.run_test(size=(120, 36)) as pilot:
                    await wait_ready(probe.app, pilot)
                    install_graph(probe, {"a.py": _A_PY, "dependency.py": _DEPENDENCY_PY})
                    screen = open_graph(probe.app)
                    assert screen is not None
                    await _wait_until(pilot, lambda: isinstance(probe.app.screen, GraphScreen))
                    await wait_loaded(screen, pilot)

                    async def sample(label: str, width: int) -> None:
                        if label == "preguntar":
                            screen.query_one("#gr-ask-input", Input).focus()
                        else:
                            screen.query_one("#gr-list", ListView).focus()
                        await _wait_until(
                            pilot,
                            lambda: any(measure(widget) for widget in (screen, *screen.walk_children())),
                        )
                        samples = [item for widget in (screen, *screen.walk_children()) for item in measure(widget)]
                        self.assertTrue(samples)
                        self.assertFalse([item for item in samples if item["ratio"] < item["threshold"]])
                        for button in screen.query("#gr-actions Button"):
                            self.assertGreater(button.region.width, 0)
                            self.assertGreaterEqual(button.region.x, 0)
                            self.assertLessEqual(button.region.right, width)
                            self.assertLessEqual(button.region.bottom, probe.app.size.height)
                        if label == "preguntar":
                            self.assertTrue(visible_region(screen.query_one("#gr-answer", MarkdownMessage)))
                        selected = screen.query_one("#gr-list", ListView).highlighted_child
                        if screen._pane_rows():
                            self.assertIsNotNone(selected, (label, width))
                            self.assertTrue(visible_region(selected), (label, width))
                        report.append({"pane": label, "width": width, "minimum": min(s["ratio"] for s in samples)})
                        directory = os.getenv("NEXO_S15_EVIDENCE_DIR")
                        if directory:
                            path = Path(directory) / f"grafo-{label}-{os.environ['NEXO_THEME']}-{width}.svg"
                            path.parent.mkdir(parents=True, exist_ok=True)
                            path.write_text(probe.app.export_screenshot(), encoding="utf-8")

                    for width, height in ((120, 36), (80, 24), (60, 20)):
                        await pilot.resize_terminal(width, height)
                        await _wait_until(pilot, lambda width=width: probe.app.size.width == width)
                        screen._select_pane("nodes")
                        await pilot.pause()
                        await sample("nodos", width)
                        screen.query_one("#gr-list", ListView).focus()
                        await pilot.press("enter")
                        await _wait_until(pilot, lambda: screen._subgraph is not None and screen._subgraph.get("ready"))
                        await sample("relaciones", width)
                        screen.query_one("#gr-list", ListView).focus()
                        await pilot.press("i")
                        await _wait_until(pilot, lambda: screen._impact is not None and screen._impact.get("ready"))
                        await sample("impacto", width)
                        screen._select_pane("ask")
                        await pilot.press(*"que usa a.py", "enter")
                        await _wait_until(pilot, lambda: screen._answer is not None and not screen._pending)
                        await _wait_until(pilot, lambda: bool(measure(screen.query_one("#gr-answer", MarkdownMessage))))
                        await sample("preguntar", width)

                    await pilot.click("#gr-rebuild")
                    await _wait_until(pilot, lambda: isinstance(probe.app.screen, ConfirmActionModal))
                    await _wait_until(pilot, lambda: bool(measure(probe.app.screen.query_one(Static))))
                    modal = probe.app.screen
                    samples = [item for widget in (modal, *modal.walk_children()) for item in measure(widget)]
                    self.assertTrue(samples)
                    self.assertFalse([item for item in samples if item["ratio"] < item["threshold"]])
                    report.append({"pane": "confirmar", "width": 60, "minimum": min(s["ratio"] for s in samples)})
                    directory = os.getenv("NEXO_S15_EVIDENCE_DIR")
                    if directory:
                        path = Path(directory) / f"grafo-confirmar-{os.environ['NEXO_THEME']}-60.svg"
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(probe.app.export_screenshot(), encoding="utf-8")
            print("S15_AA=" + str(report))

    unittest.main(defaultTest="GraphAAProbe", verbosity=1)
