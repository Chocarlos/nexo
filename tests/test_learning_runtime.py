from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig, GraphNode, NodeKind
from nexo.dream_scheduler import DreamScheduler
from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine, LearningProfile
from nexo.learning_runtime import DreamCycleResult, LearningRuntime, LearningSnapshot
from nexo.project_context import ProjectContextManager
from nexo.router import RouteDecision
from nexo.storage import JsonlStore


class _DreamGraph:
    def __init__(self, data_dir: Path) -> None:
        self.config = GraphConfig(backend_pref="dict", graphrag_enabled=True)
        self.backend = DictGraphBackend()
        self._nodes = {
            "chatbot/core.py": GraphNode(
                id="chatbot/core.py",
                kind=NodeKind.MODULE,
                path="chatbot/core.py",
                name="core.py",
                docstring_head="Runtime principal.",
            )
        }
        for node in self._nodes.values():
            self.backend.add_node(node)
        self._graph_file = data_dir / "graph" / "graph.json"

    def is_ready(self) -> bool:
        return True

    def get_node(self, node_id: str) -> GraphNode | None:
        return self._nodes.get(node_id)

    def graph_file(self) -> Path:
        return self._graph_file


def _make_runtime(
    tmp: Path,
    *,
    code_graph: object | None = None,
    code_graph_factory=None,
) -> tuple[LearningRuntime, ProjectContextManager]:
    ctx = ProjectContextManager(tmp, ".chatbot_data")
    if code_graph_factory is not None:
        code_graph = code_graph_factory(ctx)
    inventory = MagicMock(spec=ProjectInventory)
    inventory.snapshot.files = []
    engine = LearningEngine(project_context=ctx, inventory=inventory)
    memory_store = JsonlStore(tmp / ".chatbot_data" / "memory.jsonl")
    reflection_store = JsonlStore(tmp / ".chatbot_data" / "reflections.jsonl")
    workflow_store = JsonlStore(tmp / ".chatbot_data" / "workflow.jsonl")
    runtime = LearningRuntime(
        learning_engine=engine,
        project_context=ctx,
        memory_store=memory_store,
        reflection_store=reflection_store,
        workflow_store=workflow_store,
        code_graph=code_graph,
    )
    return runtime, ctx


def _make_route(deep: bool = False) -> RouteDecision:
    return RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=True,
        deep_analysis=deep,
        deterministic_response=None,
        reason="consulta_general",
    )


class TestLearningRuntimeRefresh(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.runtime, self.ctx = _make_runtime(self.tmp)

    def test_refresh_returns_learning_snapshot(self) -> None:
        snapshot = self.runtime.refresh()
        self.assertIsInstance(snapshot, LearningSnapshot)
        self.assertIsInstance(snapshot.profile, LearningProfile)

    def test_refresh_caches_result_when_not_dirty(self) -> None:
        snap1 = self.runtime.refresh()
        snap2 = self.runtime.refresh()
        self.assertIs(snap1, snap2)

    def test_mark_dirty_forces_refresh(self) -> None:
        snap1 = self.runtime.refresh()
        self.runtime.mark_dirty()
        snap2 = self.runtime.refresh()
        self.assertIsNot(snap1, snap2)

    def test_force_refresh_ignores_cache(self) -> None:
        snap1 = self.runtime.refresh()
        snap2 = self.runtime.refresh(force=True)
        self.assertIsNot(snap1, snap2)

    def test_current_delegates_to_refresh(self) -> None:
        snap = self.runtime.current()
        self.assertIsInstance(snap, LearningSnapshot)


class TestMaybeReflect(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.runtime, _ = _make_runtime(self.tmp)

    def test_reflect_when_interval_reached(self) -> None:
        last = self.runtime.maybe_reflect(
            route=_make_route(),
            retrieval=None,
            response="ok",
            turn_count=10,
            last_reflection_turn=0,
            reflection_interval_turns=5,
        )
        self.assertEqual(last, 10)
        rows = self.runtime.reflection_store.read_all()
        self.assertEqual(len(rows), 1)

    def test_no_reflect_when_interval_not_reached(self) -> None:
        last = self.runtime.maybe_reflect(
            route=_make_route(),
            retrieval=None,
            response="ok",
            turn_count=3,
            last_reflection_turn=2,
            reflection_interval_turns=5,
        )
        self.assertEqual(last, 2)
        rows = self.runtime.reflection_store.read_all()
        self.assertEqual(len(rows), 0)

    def test_deep_analysis_triggers_reflection_regardless(self) -> None:
        last = self.runtime.maybe_reflect(
            route=_make_route(deep=True),
            retrieval=None,
            response="deep result",
            turn_count=1,
            last_reflection_turn=0,
            reflection_interval_turns=100,
        )
        self.assertEqual(last, 1)

    def test_reflection_row_contains_expected_keys(self) -> None:
        self.runtime.maybe_reflect(
            route=_make_route(),
            retrieval=None,
            response="respuesta",
            turn_count=5,
            last_reflection_turn=0,
            reflection_interval_turns=5,
        )
        row = self.runtime.reflection_store.read_all()[0]
        self.assertIn("turn", row)
        self.assertIn("assumption", row)
        self.assertIn("optimization", row)

    def test_marks_runtime_dirty_after_reflection(self) -> None:
        self.runtime.refresh()
        self.assertFalse(self.runtime._dirty)
        self.runtime.maybe_reflect(
            route=_make_route(),
            retrieval=None,
            response="ok",
            turn_count=10,
            last_reflection_turn=0,
            reflection_interval_turns=5,
        )
        self.assertTrue(self.runtime._dirty)


class TestMaybeRunDreamCycle(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.runtime, self.ctx = _make_runtime(self.tmp)

    def test_does_not_run_when_not_due(self) -> None:
        # Scheduler with very high intervals. Provide a recent last_dream_at so
        # the "never ran" fast-path (empty last_dream_at) doesn't fire immediately.
        from datetime import datetime

        scheduler = DreamScheduler(turn_interval=10000, interval_seconds=10000000)
        self.runtime.dream_scheduler = scheduler
        result = self.runtime.maybe_run_dream_cycle(
            turn_count=1,
            last_dream_turn=0,
            last_dream_at=datetime.now().isoformat(timespec="seconds"),
            dream_interval_turns=100,
        )
        self.assertIsInstance(result, DreamCycleResult)
        self.assertFalse(result.ran)

    def test_runs_when_forced(self) -> None:
        result = self.runtime.maybe_run_dream_cycle(
            turn_count=1,
            last_dream_turn=0,
            last_dream_at="",
            dream_interval_turns=100,
            force=True,
        )
        self.assertTrue(result.ran)

    def test_dream_file_created_when_runs(self) -> None:
        self.runtime.maybe_run_dream_cycle(
            turn_count=1,
            last_dream_turn=0,
            last_dream_at="",
            dream_interval_turns=100,
            force=True,
        )
        dream_file = self.ctx.profile.dream_file
        self.assertTrue(dream_file.exists())

    def test_result_contains_snapshot(self) -> None:
        result = self.runtime.maybe_run_dream_cycle(
            turn_count=1,
            last_dream_turn=0,
            last_dream_at="",
            dream_interval_turns=100,
            force=True,
        )
        self.assertIsInstance(result.snapshot, LearningSnapshot)

    def test_last_dream_turn_updated(self) -> None:
        result = self.runtime.maybe_run_dream_cycle(
            turn_count=5,
            last_dream_turn=0,
            last_dream_at="",
            dream_interval_turns=100,
            force=True,
        )
        self.assertEqual(result.last_dream_turn, 5)

    def test_dream_interval_triggers_cycle(self) -> None:
        result = self.runtime.maybe_run_dream_cycle(
            turn_count=10,
            last_dream_turn=0,
            last_dream_at="",
            dream_interval_turns=5,
        )
        self.assertTrue(result.ran)

    def test_dream_cycle_generates_graphrag_summaries_when_enabled(self) -> None:
        runtime, ctx = _make_runtime(
            self.tmp,
            code_graph_factory=lambda ctx: _DreamGraph(ctx.profile.data_dir),
        )

        result = runtime.maybe_run_dream_cycle(
            turn_count=1,
            last_dream_turn=0,
            last_dream_at="",
            dream_interval_turns=100,
            force=True,
        )

        self.assertTrue(result.ran)
        self.assertTrue((ctx.profile.data_dir / "graph" / "communities" / "community_0000.json").exists())
        self.assertIn("Comunidades GraphRAG", ctx.profile.dream_file.read_text(encoding="utf-8"))


class TestDreamContext(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.runtime, self.ctx = _make_runtime(self.tmp)

    def test_returns_empty_when_no_dream_file(self) -> None:
        self.assertEqual(self.runtime.dream_context(), "")

    def test_returns_content_when_dream_file_exists(self) -> None:
        dream_file = self.ctx.profile.dream_file
        dream_file.parent.mkdir(parents=True, exist_ok=True)
        dream_file.write_text("# Estado consolidado\n- tarea 1", encoding="utf-8")
        result = self.runtime.dream_context()
        self.assertIn("Estado consolidado", result)

    def test_truncates_long_dream_file(self) -> None:
        dream_file = self.ctx.profile.dream_file
        dream_file.parent.mkdir(parents=True, exist_ok=True)
        dream_file.write_text("x" * 5000, encoding="utf-8")
        result = self.runtime.dream_context()
        self.assertLessEqual(len(result), 1300)


def _build_real_graph(root: Path) -> CodeKnowledgeGraph:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (root / "pkg" / "b.py").write_text(
        "from pkg.a import helper\n\n\ndef run():\n    return helper()\n", encoding="utf-8"
    )
    paths = ["pkg/__init__.py", "pkg/a.py", "pkg/b.py"]
    inv = SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
        snapshot=SimpleNamespace(files=[SimpleNamespace(path=p, content_hash="") for p in paths]),
    )
    graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inv)
    graph.build_from_inventory()
    return graph


class TestLearningProfilePropagatesToGraph(unittest.TestCase):
    """GAP 1: refresh() entrega el LearningProfile fresco al code graph compartido."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_refresh_pushes_profile_to_graph(self) -> None:
        class _SpyGraph:
            def __init__(self) -> None:
                self.received: object | None = None

            def update_learning_profile(self, profile: object) -> None:
                self.received = profile

        spy = _SpyGraph()
        runtime, _ = _make_runtime(self.tmp, code_graph=spy)
        snapshot = runtime.refresh(force=True)
        # El grafo recibe EXACTAMENTE el profile del snapshot (mismo objeto).
        self.assertIs(spy.received, snapshot.profile)

    def test_refresh_survives_graph_without_update_api(self) -> None:
        # Un code_graph que no expone update_learning_profile no debe romper el refresh.
        runtime, _ = _make_runtime(self.tmp, code_graph=object())
        snapshot = runtime.refresh(force=True)
        self.assertIsInstance(snapshot, LearningSnapshot)

    def test_refresh_updates_built_graph_node_risk(self) -> None:
        graph = _build_real_graph(self.tmp / "repo")
        self.assertEqual(graph.get_node("pkg/a.py").risk_score, 0.0)  # type: ignore[union-attr]

        ctx = ProjectContextManager(self.tmp, ".chatbot_data")
        inventory = MagicMock(spec=ProjectInventory)
        inventory.snapshot.files = []
        engine = LearningEngine(project_context=ctx, inventory=inventory)

        class _Meta:
            pattern_lines: tuple[str, ...] = ()
            recommended_actions: tuple[str, ...] = ()

            def to_dict(self) -> dict[str, object]:
                return {"module_risk_scores": {"pkg/a.py": 0.9}}

        class _MetaReflector:
            def load(self) -> _Meta:
                return _Meta()

        runtime = LearningRuntime(
            learning_engine=engine,
            project_context=ctx,
            memory_store=JsonlStore(self.tmp / ".chatbot_data" / "memory.jsonl"),
            reflection_store=JsonlStore(self.tmp / ".chatbot_data" / "reflections.jsonl"),
            workflow_store=JsonlStore(self.tmp / ".chatbot_data" / "workflow.jsonl"),
            meta_reflector=_MetaReflector(),  # type: ignore[arg-type]
            code_graph=graph,
        )
        snapshot = runtime.refresh(force=True)
        # El profile construido lleva el riesgo (via meta-reflexion)...
        self.assertEqual(snapshot.profile.module_risk_scores.get("pkg/a.py"), 0.9)
        # ...y el nodo YA construido del grafo lo hereda en runtime.
        self.assertEqual(graph.get_node("pkg/a.py").risk_score, 0.9)  # type: ignore[union-attr]


class TestKpiLearningContext(unittest.TestCase):
    def test_empty_rows_returns_empty_string(self) -> None:
        result = LearningRuntime._kpi_learning_context([], LearningProfile.empty())
        self.assertEqual(result, "")

    def test_includes_revise_rate(self) -> None:
        rows = [
            {"validation_status": "REVISE"},
            {"validation_status": "PASS"},
        ]
        result = LearningRuntime._kpi_learning_context(rows, LearningProfile.empty())
        self.assertIn("50.0%", result)

    def test_includes_rollback_rate(self) -> None:
        rows = [
            {"runtime_task_state": {"status": "rolled_back"}},
            {"runtime_task_state": {"status": "completed"}},
        ]
        result = LearningRuntime._kpi_learning_context(rows, LearningProfile.empty())
        self.assertIn("rollbacks", result.lower())

    def test_includes_top_risk_modules(self) -> None:
        profile = LearningProfile.empty()
        object.__setattr__(profile, "module_risk_scores", {"chatbot/core.py": 0.9})
        rows = [{"validation_status": "PASS"}]
        result = LearningRuntime._kpi_learning_context(rows, profile)
        self.assertIn("core.py", result)


class TestRecordWorkflowTrace(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.runtime, _ = _make_runtime(self.tmp)

    def test_appends_to_workflow_store(self) -> None:
        route = _make_route()
        validation = MagicMock()
        validation.status = "PASS"
        validation.issues = []
        self.runtime.record_workflow_trace(
            turn_count=1,
            project_id="proj-1",
            route=route,
            retrieval=None,
            response="respuesta",
            effective_mode="programacion",
            model_alias="local_fast",
            prompt_tokens=100,
            workflow_nodes=["routing", "pipeline"],
            validation=validation,
            pipeline_run=None,
            last_task_state=None,
        )
        rows = self.runtime.workflow_store.read_all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["turn"], 1)

    def test_marks_dirty_after_record(self) -> None:
        self.runtime.refresh()
        route = _make_route()
        validation = MagicMock()
        validation.status = "PASS"
        validation.issues = []
        self.runtime.record_workflow_trace(
            turn_count=2,
            project_id="proj-1",
            route=route,
            retrieval=None,
            response="ok",
            effective_mode="programacion",
            model_alias="local_fast",
            prompt_tokens=50,
            workflow_nodes=[],
            validation=validation,
            pipeline_run=None,
            last_task_state=None,
        )
        self.assertTrue(self.runtime._dirty)


if __name__ == "__main__":
    unittest.main()
