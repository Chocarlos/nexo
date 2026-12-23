from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from nexo.ask_user import ARTIFACT_PENDING_KEY, AskOption, AskUserRequest, pending_request
from nexo.contracts import AgentAction as ContractAgentAction
from nexo.contracts import TaskRuntimeState
from nexo.jobs import AgentJob
from nexo.network_policy import NetworkPolicy
from nexo.pipeline_types import PipelineInterpretation, PipelinePlan, PipelineRun
from nexo.plan_engine import PlanEngine
from nexo.project_context import ProjectContextManager
from nexo.prompting import PromptComposer
from nexo.redaction import contains_secret
from nexo.router import RouteDecision
from nexo.runtime.scheduler import RuntimeScheduler
from nexo.turn_validation import append_completion_checklist
from nexo.web_tools import WebToolRunner


def _job(**overrides) -> AgentJob:
    defaults = {
        "kind": "debug",
        "objective": "fix bug",
        "input_query": "fix bug",
        "priority": 0,
        "artifacts": {},
        "affected_paths": (),
        "requires_approval": False,
    }
    status = overrides.pop("status", None)
    defaults.update(overrides)
    job = AgentJob.create(**defaults)
    return job.transition_to(status) if status else job


def _route(reason: str = "general") -> RouteDecision:
    return RouteDecision(
        mode_override="",
        model_alias="local_default",
        requires_retrieval=True,
        deep_analysis=False,
        deterministic_response=None,
        reason=reason,
    )


def _pipeline_run(*, files_per_depth: tuple[tuple[str, ...], ...] = ()) -> PipelineRun:
    interpretation = PipelineInterpretation(
        raw_query="test query",
        effective_query="test query",
        kind="general",
        target_paths=(),
        reference_paths=(),
        output_paths=(),
        expects_patch=False,
    )
    plan = PipelinePlan(
        steps=(),
        read_targets=(),
        subtasks=(),
        response_contract="",
        should_validate=False,
    )
    return PipelineRun(
        interpretation=interpretation,
        plan=plan,
        gathered_files=(),
        gathered_context="",
        task_state=TaskRuntimeState(status="idle", current_step="", loop_iteration=0),
        files_per_depth=files_per_depth,
    )


class AskUserCoverageTests(unittest.TestCase):
    def test_recommended_option_must_be_valid(self) -> None:
        with self.assertRaises(ValueError):
            AskUserRequest(
                question="elige una opcion",
                options=(AskOption("yes", "Yes"),),
                recommended_option="no",
            )

    def test_pending_request_invalid_payload_returns_none(self) -> None:
        artifacts = {
            ARTIFACT_PENDING_KEY: {
                "question": "elige una opcion",
                "options": [{"id": "yes", "label": "Yes"}],
                "recommended_option": "no",
            }
        }
        self.assertIsNone(pending_request(artifacts))


class ActionHelpersCoverageTests(unittest.TestCase):
    def test_pending_patch_from_action_returns_none_for_non_dict_changes(self) -> None:
        from nexo.actions import _pending_patch_from_action

        action = ContractAgentAction(name="propose_patch", args={"changes": ["not-a-dict"]})
        result = _pending_patch_from_action(action, SimpleNamespace(patcher=None))
        self.assertIsNone(result)


class AgentActionExecutorCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        (self.root / ".git").mkdir()
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_run_safe_command_requires_shell_runner(self) -> None:
        from nexo.agent_actions import ActionExecutor, AgentAction

        executor = ActionExecutor(project_context=self.project_context)
        action = AgentAction(action_type="run_safe_command", args={"command": "echo hi"})
        with self.assertRaises(ValueError):
            executor._execute_run_safe_command(action)

    def test_propose_patch_requires_patcher(self) -> None:
        from nexo.agent_actions import ActionExecutor, AgentAction

        executor = ActionExecutor(project_context=self.project_context)
        action = AgentAction(action_type="propose_patch", args={"changes": []})
        with self.assertRaises(ValueError):
            executor._execute_propose_patch(action)


class PlanEngineCoverageTests(unittest.TestCase):
    def test_code_edit_contract_mentions_structured_changes(self) -> None:
        engine = PlanEngine(activity_logger=MagicMock())
        interpretation = PipelineInterpretation(
            raw_query="actualiza el archivo",
            effective_query="actualiza el archivo",
            kind="code_edit",
            target_paths=("chatbot/core.py",),
            reference_paths=(),
            output_paths=(),
            expects_patch=True,
        )
        contract = engine.response_contract(interpretation, _route(), "programacion")
        self.assertIn("changes", contract)


class PipelineRunCoverageTests(unittest.TestCase):
    def test_reasoning_phase_summary_skips_empty_depth_levels(self) -> None:
        summary = _pipeline_run(files_per_depth=((), ("chatbot/core.py",))).reasoning_phase_summary()
        self.assertNotIn("nivel 0", summary)
        self.assertIn("nivel 1", summary)


class PromptComposerCoverageTests(unittest.TestCase):
    def test_reload_project_instructions_returns_new_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("project notes", encoding="utf-8")
            inventory = MagicMock()
            inventory.snapshot.files = []
            composer = PromptComposer(
                base_prompt="base",
                project_name="demo",
                project_root=root,
                inventory=inventory,
            )
            (root / "NEXO.md").write_text("# instructions", encoding="utf-8")
            source = composer.reload_project_instructions()
            self.assertIsNotNone(source)
            assert source is not None
            self.assertEqual(source.filename, "NEXO.md")


class MissionVerificationCoverageTests(unittest.TestCase):
    def test_next_action_for_pending_approval_is_explicit(self) -> None:
        from nexo.mission_verification import MissionVerifier

        result = MissionVerifier._next_action_for_failed(("no_pending_approval",))
        self.assertIn("aprobacion", result)


class WebToolsCoverageTests(unittest.TestCase):
    def test_fetcher_exception_returns_error_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = WebToolRunner(
                data_dir=Path(tmp),
                policy=NetworkPolicy(),
                fetcher=lambda _: (_ for _ in ()).throw(RuntimeError("boom")),
            )
            result = runner.run(
                "docs_fetch",
                url="https://docs.python.org/3/library/json.html",
                approved=True,
            )
            self.assertEqual(result.status, "error")
            # El motivo redacta la clase de la excepcion (no filtra tipos internos).
            self.assertIn("boom", result.reason)
            self.assertNotIn("RuntimeError", result.reason)


class AgentProfilesCoverageTests(unittest.TestCase):
    def test_registry_to_dict_includes_profiles(self) -> None:
        from nexo.agent_profiles import AgentProfileRegistry

        data = AgentProfileRegistry().to_dict()
        self.assertIn("profiles", data)
        self.assertGreater(len(data["profiles"]), 0)


class ProjectInstructionsCoverageTests(unittest.TestCase):
    def test_source_to_dict_reports_content_length(self) -> None:
        from nexo.project_instructions import ProjectInstructionSource

        source = ProjectInstructionSource(
            path="NEXO.md",
            filename="NEXO.md",
            priority=1,
            content="hello world",
            reason="preferred source",
        )
        data = source.to_dict()
        self.assertEqual(data["content_chars"], 11)
        self.assertNotIn("content", data)


class RedactionCoverageTests(unittest.TestCase):
    def test_contains_secret_detects_known_secret(self) -> None:
        self.assertTrue(contains_secret("api_key=sk-abcdefghijklmnop1234567890"))


class TurnValidationCoverageTests(unittest.TestCase):
    def test_empty_completion_checklist_keeps_response_intact(self) -> None:
        self.assertEqual(append_completion_checklist("ok", ()), "ok")


class RuntimeSchedulerCoverageTests(unittest.TestCase):
    def test_conflict_listing_errors_make_scheduler_wait(self) -> None:
        manager = MagicMock()
        manager.list_conflicts.side_effect = RuntimeError("boom")
        scheduler = RuntimeScheduler(conflict_resolution=manager)
        self.assertTrue(scheduler._is_waiting_on_conflict(_job()))


class HttpRoutesCoverageTests(unittest.TestCase):
    def test_dispatch_post_returns_404_when_no_route_matches(self) -> None:
        from nexo.http_routes import dispatch_post

        handler = MagicMock()
        with (
            patch("nexo.http_routes.dispatch_control_post", return_value=False),
            patch("nexo.http_routes.dispatch_context_post", return_value=False),
            patch("nexo.http_routes.dispatch_conversation_post", return_value=False),
            patch("nexo.http_routes.dispatch_runtime_post", return_value=False),
        ):
            dispatch_post(handler, parsed=object())
        handler._json.assert_called_once_with(404, {"error": "not found"})


if __name__ == "__main__":
    unittest.main()
