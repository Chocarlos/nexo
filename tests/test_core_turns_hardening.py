from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.config import Settings
from nexo.contracts import TaskRuntimeState
from nexo.core import ChatbotEngine
from nexo.native_tool_state import NativeToolApprovalRequired, NativeToolLoopError
from nexo.ollama_client import ChatClientError
from nexo.pipeline import PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.response_cycle import ResponseCycleResult
from nexo.router import RouteDecision
from nexo.validator import ValidationResult


def _route() -> RouteDecision:
    return RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response=None,
        reason="general_query",
    )


def _pipeline_run() -> PipelineRun:
    return PipelineRun(
        interpretation=PipelineInterpretation(
            raw_query="hola",
            effective_query="hola",
            kind="general",
            target_paths=(),
            reference_paths=(),
            output_paths=(),
            expects_patch=False,
        ),
        plan=PipelinePlan(
            steps=("respond",),
            read_targets=(),
            subtasks=(),
            response_contract="prose",
            should_validate=False,
        ),
        gathered_files=(),
        gathered_context="",
        task_state=TaskRuntimeState(status="completed", current_step="respond", loop_iteration=0),
    )


def _cycle_result(response: str) -> ResponseCycleResult:
    pipeline_run = _pipeline_run()
    return ResponseCycleResult(
        response=response,
        prompt_tokens=0,
        nodes=("router",),
        validation=ValidationResult(status="PASS"),
        pending_patch=None,
        pipeline_run=pipeline_run,
        last_task_state=pipeline_run.task_state,
        last_model_alias_used="local_fast",
        model_notice="",
    )


class LedgerGuardBestEffortTests(unittest.TestCase):
    """Regression: a failing evidence-ledger write must not abort a resolved turn.

    Mirrors the flaw_report finding for chatbot/core_turns.py:281-289
    ("Ledger rotation/append errors are unguarded on the conversational-turn path").
    """

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"core-turns-hardening-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root),
            self.root,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run_turn_with_failing_ledger(self, expected_response: str) -> str:
        self.assertIsNotNone(self.engine.tool_evidence_ledger)

        def _boom(*args, **kwargs):
            raise PermissionError("rename del ledger bloqueado por handle concurrente")

        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch("nexo.core.TaskRouter.route", return_value=_route()):
                with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                    with patch.object(self.engine, "_run_agentic_prepass", return_value=None):
                        with patch.object(
                            self.engine.response_cycle,
                            "run",
                            return_value=_cycle_result(expected_response),
                        ):
                            with patch.object(
                                self.engine.tool_evidence_ledger,
                                "record_response_guard",
                                side_effect=_boom,
                            ):
                                return self.engine._process_turn("hola", classified_intent=None)

    def test_ledger_record_failure_does_not_abort_turn(self) -> None:
        # Without the try/except wrap, record_response_guard's PermissionError
        # propagates out of _process_turn and the already-computed response is lost.
        response = self._run_turn_with_failing_ledger("respuesta de prueba")
        self.assertEqual(response, "respuesta de prueba")

    def test_ledger_record_failure_is_logged_in_spanish(self) -> None:
        with patch.object(self.engine.activity_logger, "warning") as warn:
            self._run_turn_with_failing_ledger("otra respuesta")
        messages = [call.args[0] for call in warn.call_args_list if call.args]
        self.assertTrue(
            any("evidencia del guard de respuesta" in message for message in messages),
            f"Se esperaba un aviso en espanol sobre el fallo del ledger; se obtuvo: {messages}",
        )

    def test_model_provider_error_blocks_job_without_crashing_turn(self) -> None:
        with patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False):
            with patch("nexo.core.TaskRouter.route", return_value=_route()):
                with patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None):
                    with patch.object(self.engine, "_run_agentic_prepass", return_value=None):
                        with patch.object(
                            self.engine.response_cycle,
                            "run",
                            side_effect=ChatClientError("timeout del proveedor local"),
                        ):
                            response = self.engine._process_turn("hola", classified_intent=None)

        self.assertIn("proveedor de modelo fallo", response)
        self.assertIn("timeout del proveedor local", response)
        self.assertIsNotNone(self.engine.last_task_state)
        self.assertEqual(self.engine.last_task_state.status, "blocked")
        self.assertEqual(self.engine.last_task_state.current_step, "model_call")
        stored_job = self.engine.agent_runtime.get_job(self.engine.agent_runtime.active_job_id)
        self.assertEqual(stored_job.status, "blocked")
        self.assertEqual(stored_job.artifacts["model_error"], "timeout del proveedor local")

    def test_native_tool_stop_blocks_without_claiming_a_model_failure(self) -> None:
        for error, step in (
            (NativeToolApprovalRequired("La herramienta necesita permiso del host"), "tool_approval"),
            (NativeToolLoopError("La herramienta no pudo concluir"), "tool_loop"),
        ):
            with (
                self.subTest(step=step),
                patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
                patch("nexo.core.TaskRouter.route", return_value=_route()),
                patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None),
                patch.object(self.engine, "_run_agentic_prepass", return_value=None),
                patch.object(self.engine.response_cycle, "run", side_effect=error) as call,
            ):
                response = self.engine._process_turn("hola", classified_intent=None)
                call.assert_called_once()
                job = self.engine.agent_runtime.get_job(self.engine.agent_runtime.active_job_id)
                self.assertEqual(job.status, "blocked")
                self.assertEqual(job.task_state["current_step"], step)
                self.assertEqual(job.artifacts["tool_loop_error"], str(error))
                self.assertNotIn("model_error", job.artifacts)
                self.assertNotIn("proveedor de modelo fallo", response)
                if step == "tool_approval":
                    self.assertIn("Reintenta el turno", response)
                    self.assertNotIn("Bandeja", response)


class RecordTurnGoldenTests(unittest.TestCase):
    """NX-09 B0: fija los kwargs que _process_turn pasa a attach_cycle_result y a
    exchange_recorder.record ANTES de extraer _record_turn. Especialmente los
    flags derivados awaiting_approval/blocked/failed y workflow_nodes."""

    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"record-turn-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "example.py").write_text("print('hola')\n", encoding="utf-8")
        self.engine = ChatbotEngine._create_for_project(Settings(workspace_path=self.root), self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run_capturing(self, cycle_result):
        """Corre _process_turn con response_cycle.run mockeado y captura los kwargs
        de attach_cycle_result y exchange_recorder.record."""
        captured: dict[str, dict] = {}
        orig_attach = self.engine.agent_runtime.attach_cycle_result
        orig_record = self.engine.exchange_recorder.record

        def spy_attach(job_id, **kwargs):
            captured["attach"] = kwargs
            return orig_attach(job_id, **kwargs)

        def spy_record(**kwargs):
            captured["record"] = kwargs
            return orig_record(**kwargs)

        def spy_cycle_run(*args, **kwargs):
            captured["cycle"] = {"args": args, "kwargs": kwargs}
            return cycle_result

        with (
            patch.object(self.engine, "_maybe_run_dream_cycle", return_value=False),
            patch("nexo.core.TaskRouter.route", return_value=_route()),
            patch.object(self.engine.response_cycle, "build_retrieval_context", return_value=None),
            patch.object(self.engine, "_run_agentic_prepass", return_value=None),
            patch.object(self.engine.response_cycle, "run", side_effect=spy_cycle_run),
            patch.object(self.engine.agent_runtime, "attach_cycle_result", side_effect=spy_attach),
            patch.object(self.engine.exchange_recorder, "record", side_effect=spy_record),
        ):
            response = self.engine._process_turn("hola", classified_intent=None)
        return response, captured

    def test_clean_turn_record_kwargs(self) -> None:
        response, captured = self._run_capturing(_cycle_result("respuesta limpia"))
        self.assertEqual(response, "respuesta limpia")
        attach = captured["attach"]
        self.assertFalse(attach["awaiting_approval"])
        self.assertFalse(attach["blocked"])
        self.assertFalse(attach["failed"])
        self.assertEqual(attach["artifacts"]["workflow_nodes"], ["router"])
        bridge = attach["artifacts"]["persistent_job_bridge"]
        self.assertEqual(bridge["pending_patch_source"], "")
        self.assertFalse(bridge["patch_conflict"])
        # exchange_recorder recibe el mismo workflow_nodes y model_alias.
        self.assertEqual(captured["record"]["workflow_nodes"], ["router"])
        self.assertEqual(captured["record"]["response"], "respuesta limpia")

    def test_process_turn_passes_interpretation_into_response_cycle(self) -> None:
        _response, captured = self._run_capturing(_cycle_result("respuesta limpia"))
        kwargs = captured["cycle"]["kwargs"]

        self.assertIsNotNone(kwargs["interpretation"])
        self.assertIsNotNone(kwargs["strategy_decision"])
        self.assertEqual(kwargs["interpretation"].kind, "general")

    def test_blocked_failed_turn_record_flags(self) -> None:
        blocked_state = TaskRuntimeState(status="blocked", current_step="respond", loop_iteration=0)
        cycle = _cycle_result("bloqueada")
        cycle = cycle.__class__(
            **{
                **{k: getattr(cycle, k) for k in cycle.__dataclass_fields__},
                "last_task_state": blocked_state,
                "validation": ValidationResult(status="FAIL", issues=("boom",)),
            }
        )
        _response, captured = self._run_capturing(cycle)
        attach = captured["attach"]
        self.assertTrue(attach["blocked"])
        self.assertTrue(attach["failed"])
        self.assertFalse(attach["awaiting_approval"])


if __name__ == "__main__":
    unittest.main()
