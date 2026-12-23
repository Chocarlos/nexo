from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.contracts import ReasoningEffort
from nexo.pipeline_types import (
    PipelineInterpretation,
    PipelinePlan,
    PipelineRun,
)
from nexo.prompting import PromptComposer
from nexo.router import RouteDecision


def _make_route(reason: str = "consulta_general", effort: ReasoningEffort = ReasoningEffort.MEDIUM) -> RouteDecision:
    return RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=True,
        deep_analysis=False,
        deterministic_response=None,
        reason=reason,
        reasoning_effort=effort,
    )


def _make_run(kind: str = "general", gathered: tuple = (), strategy_summary: str = "") -> PipelineRun:
    interpretation = PipelineInterpretation(
        raw_query="query",
        effective_query="query",
        kind=kind,
        target_paths=(),
        reference_paths=(),
        output_paths=(),
        expects_patch=False,
    )
    plan = PipelinePlan(steps=(), read_targets=(), subtasks=(), response_contract="", should_validate=False)
    return PipelineRun(
        interpretation=interpretation,
        plan=plan,
        gathered_files=gathered,
        gathered_context="",
        strategy_summary=strategy_summary,
    )


def _make_composer() -> PromptComposer:
    tmp = tempfile.mkdtemp()
    root = Path(tmp)
    inventory = MagicMock()
    inventory.snapshot.files = []
    return PromptComposer(
        base_prompt="Eres un asistente tecnico.",
        project_name="TestProj",
        project_root=root,
        inventory=inventory,
    )


class TestBuildSystemPrompt(unittest.TestCase):
    def setUp(self) -> None:
        self.composer = _make_composer()
        self.route = _make_route()

    def _build(self, user_input: str = "explica algo", **kwargs) -> str:
        return self.composer.build_system_prompt(
            user_input=user_input,
            effective_mode=kwargs.get("effective_mode", "programacion"),
            route_reason=kwargs.get("route_reason", "consulta_general"),
            learning_context=kwargs.get("learning_context", ""),
            dream_context=kwargs.get("dream_context", ""),
            recent_changes=kwargs.get("recent_changes", ""),
            looks_like_error_trace=kwargs.get("looks_like_error_trace", lambda t: False),
            looks_like_fix_request=kwargs.get("looks_like_fix_request", lambda t: False),
            looks_like_generate_request=kwargs.get("looks_like_generate_request", lambda t: False),
            reasoning_effort=kwargs.get("reasoning_effort", ReasoningEffort.MEDIUM),
            prompt_profile=kwargs.get("prompt_profile", "standard"),
        )

    def test_includes_base_prompt(self) -> None:
        result = self._build()
        self.assertIn("asistente tecnico", result)

    def test_includes_project_name(self) -> None:
        result = self._build()
        self.assertIn("TestProj", result)

    def test_error_trace_adds_guidance(self) -> None:
        result = self._build(looks_like_error_trace=lambda t: True)
        self.assertIn("causa", result.lower())

    def test_fix_request_adds_fix_guidance(self) -> None:
        result = self._build(looks_like_fix_request=lambda t: True)
        self.assertIn("fix", result.lower())

    def test_generate_request_adds_generate_guidance(self) -> None:
        result = self._build(looks_like_generate_request=lambda t: True)
        self.assertIn("path=", result.lower())

    def test_revision_mode_included(self) -> None:
        result = self._build(effective_mode="revision")
        self.assertIn("revision", result.lower())

    def test_depuracion_mode_included(self) -> None:
        result = self._build(effective_mode="depuracion")
        self.assertIn("depuracion", result.lower())


class TestPreCallReflection(unittest.TestCase):
    def setUp(self) -> None:
        self.composer = _make_composer()

    def test_includes_retrieval_paths(self) -> None:
        result = PromptComposer.pre_call_reflection(
            user_input="test",
            retrieval_paths=("app.py", "core.py"),
            route=_make_route(),
            effective_mode="programacion",
            looks_like_error_trace=lambda t: False,
        )
        self.assertIn("app.py", result)

    def test_no_retrieval_paths_shows_placeholder(self) -> None:
        result = PromptComposer.pre_call_reflection(
            user_input="test",
            retrieval_paths=(),
            route=_make_route(),
            effective_mode="programacion",
            looks_like_error_trace=lambda t: False,
        )
        self.assertIn("no se recuperaron", result.lower())

    def test_error_trace_adds_validation_note(self) -> None:
        result = PromptComposer.pre_call_reflection(
            user_input="Traceback error",
            retrieval_paths=(),
            route=_make_route(),
            effective_mode="programacion",
            looks_like_error_trace=lambda t: True,
        )
        self.assertIn("causa raiz", result.lower())

    def test_revision_mode_adds_risk_note(self) -> None:
        result = PromptComposer.pre_call_reflection(
            user_input="revisa este modulo",
            retrieval_paths=(),
            route=_make_route(),
            effective_mode="revision",
            looks_like_error_trace=lambda t: False,
        )
        self.assertIn("riesgo", result.lower())

    def test_route_reason_included(self) -> None:
        result = PromptComposer.pre_call_reflection(
            user_input="q",
            retrieval_paths=(),
            route=_make_route(reason="fix_request"),
            effective_mode="programacion",
            looks_like_error_trace=lambda t: False,
        )
        self.assertIn("fix_request", result)

    def test_starts_with_reflexion_header(self) -> None:
        result = PromptComposer.pre_call_reflection(
            user_input="q",
            retrieval_paths=(),
            route=_make_route(),
            effective_mode="programacion",
            looks_like_error_trace=lambda t: False,
        )
        self.assertTrue(result.startswith("Reflexion"))


class TestCompressDynamicContext(unittest.TestCase):
    def test_under_limit_returns_all(self) -> None:
        items = ("a", "b", "c")
        result = PromptComposer.compress_dynamic_context(items, limit=5)
        self.assertEqual(result, list(items))

    def test_over_limit_returns_exactly_limit(self) -> None:
        items = tuple(f"item {i}" for i in range(10))
        result = PromptComposer.compress_dynamic_context(items, limit=3)
        self.assertEqual(len(result), 3)

    def test_file_path_items_scored_higher(self) -> None:
        items = (
            "generic note",
            "chatbot/core.py was patched",
            "another generic note x",
            "chatbot/pipeline.py riesgo alto",
        )
        result = PromptComposer.compress_dynamic_context(items, limit=2)
        self.assertTrue(any(".py" in item for item in result))

    def test_empty_items_returns_empty(self) -> None:
        result = PromptComposer.compress_dynamic_context((), limit=5)
        self.assertEqual(result, [])


class TestTaskInterpretation(unittest.TestCase):
    def test_fix_request_route(self) -> None:
        result = PromptComposer.task_interpretation("arregla esto", _make_route(reason="fix_request"), "programacion")
        self.assertIn("fix", result.lower())

    def test_revision_mode(self) -> None:
        result = PromptComposer.task_interpretation("revisa", _make_route(), "revision")
        self.assertIn("revision", result.lower())

    def test_traceback_in_input(self) -> None:
        result = PromptComposer.task_interpretation("Traceback (most recent call last):", _make_route(), "programacion")
        self.assertIn("error", result.lower())

    def test_structural_analysis_route(self) -> None:
        result = PromptComposer.task_interpretation(
            "explica arquitectura", _make_route(reason="analisis_estructural"), "programacion"
        )
        self.assertIn("arquitectura", result.lower())

    def test_generic_query(self) -> None:
        result = PromptComposer.task_interpretation("hola", _make_route(reason="consulta_general"), "programacion")
        self.assertIn("tecnica", result.lower())


class TestStrategyForRoute(unittest.TestCase):
    def test_generate_module_mentions_conventions(self) -> None:
        result = PromptComposer.strategy_for_route(
            _make_route(), "programacion", _make_run("generate_module"), "local_fast", "standard", ()
        )
        self.assertIn("patcher", result.lower())

    def test_fix_request_mentions_patch(self) -> None:
        result = PromptComposer.strategy_for_route(
            _make_route(reason="fix_request"), "programacion", _make_run(), "local_fast", "standard", ()
        )
        self.assertIn("patch", result.lower())

    def test_revision_mode_mentions_riesgos(self) -> None:
        result = PromptComposer.strategy_for_route(_make_route(), "revision", _make_run(), "local_fast", "standard", ())
        self.assertIn("riesgo", result.lower())


class TestExpectedOutputShape(unittest.TestCase):
    def test_generate_module_mentions_path(self) -> None:
        result = PromptComposer.expected_output_shape("crea un modulo", "programacion", _make_run("generate_module"))
        self.assertIn("path=", result.lower())

    def test_revision_mode_mentions_hallazgos(self) -> None:
        result = PromptComposer.expected_output_shape("revisa esto", "revision", _make_run())
        self.assertIn("hallazgos", result.lower())

    def test_fix_request_mentions_causa_raiz(self) -> None:
        result = PromptComposer.expected_output_shape("arregla este bug", "programacion", _make_run())
        self.assertIn("causa raiz", result.lower())

    def test_traceback_input_mentions_diagnostico(self) -> None:
        result = PromptComposer.expected_output_shape("Traceback error here", "programacion", _make_run())
        self.assertIn("diagnostico", result.lower())


class TestRecentlyChangedFiles(unittest.TestCase):
    def test_empty_inventory_returns_empty(self) -> None:
        composer = _make_composer()
        composer.inventory.snapshot.files = []
        self.assertEqual(composer.recently_changed_files(), "")

    def test_files_in_inventory_returned(self) -> None:
        composer = _make_composer()
        file_mock = MagicMock()
        file_mock.path = "app.py"
        file_mock.mtime = 12345.0
        composer.inventory.snapshot.files = [file_mock]
        result = composer.recently_changed_files()
        self.assertIn("app.py", result)


if __name__ == "__main__":
    unittest.main()
