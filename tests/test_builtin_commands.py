from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.commands.base import CommandContext, CommandResult
from nexo.commands.builtin import BuiltinCommandPlugin, LocalCommandHandler
from nexo.contracts import TaskRuntimeState
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.shell_runner import PendingAction

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_context(**overrides) -> CommandContext:
    ctx = MagicMock(spec=CommandContext)
    ctx.pending_action = None
    ctx.pending_patch = None
    ctx.pending_plan = None
    ctx.agent_runtime = None
    ctx.shell_runner = MagicMock()
    ctx.patcher = MagicMock()
    ctx.inventory = MagicMock()
    ctx.project_context = MagicMock()
    ctx.activity_logger = MagicMock()
    ctx.current_mode = "programacion"
    ctx.last_task_state = None
    ctx.reasoning_effort_override = ""
    ctx.show_reasoning = False
    ctx.max_command_output_chars = 4000
    ctx.max_file_read_chars = 8000
    ctx.model_status = ""
    ctx.embedding_status = ""
    ctx.dream_status = ""
    ctx.session_turn_count = 0
    ctx.workflow_store = None
    ctx.context_drift = None
    ctx.learning_runtime = None
    ctx.pipeline = None
    ctx.operational_memory = None
    ctx.event_bus = None
    ctx.safety_monitor = None
    ctx.repair_callback = None
    ctx.command_plugin_diagnostics = ()
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


PLUGIN = BuiltinCommandPlugin()


class _Snapshot:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def to_dict(self) -> dict:
        return dict(self._payload)


# ---------------------------------------------------------------------------
# _normalize
# ---------------------------------------------------------------------------


class TestBuiltinNormalize(unittest.TestCase):
    def test_lowercases(self) -> None:
        self.assertEqual(BuiltinCommandPlugin._normalize("HELLO"), "hello")

    def test_strips_whitespace(self) -> None:
        self.assertEqual(BuiltinCommandPlugin._normalize("  hi  "), "hi")

    def test_collapses_internal_spaces(self) -> None:
        self.assertEqual(BuiltinCommandPlugin._normalize("a   b  c"), "a b c")

    def test_empty_string(self) -> None:
        self.assertEqual(BuiltinCommandPlugin._normalize(""), "")

    def test_strips_unicode_and_mojibake_bom_prefixes(self) -> None:
        self.assertEqual(BuiltinCommandPlugin._normalize("\ufeff/TICK"), "/tick")
        self.assertEqual(BuiltinCommandPlugin._normalize("ï»¿/tick"), "/tick")


# ---------------------------------------------------------------------------
# _matches_strict_confirmation
# ---------------------------------------------------------------------------


class TestMatchesStrictConfirmation(unittest.TestCase):
    def _make_patch_with_token(self, token: str) -> PendingPatch:
        return PendingPatch(
            changes=(ProposedFileChange(path="f.py", content="x", language="python"),),
            confirmation_policy="confirm_strict",
            confirmation_token=token,
        )

    def _make_action_with_token(self, token: str) -> PendingAction:
        return PendingAction(
            description="accion",
            argv=["git", "status"],
            cwd="/tmp",
            requires_confirmation=True,
            confirmation_policy="confirm_strict",
            confirmation_token=token,
        )

    def test_patch_strict_match(self) -> None:
        ctx = _make_context(pending_patch=self._make_patch_with_token("CONFIRM-PATCH"))
        result = BuiltinCommandPlugin._matches_strict_confirmation("confirm-patch", ctx)
        self.assertEqual(result, "patch")

    def test_patch_strict_no_match(self) -> None:
        ctx = _make_context(pending_patch=self._make_patch_with_token("CONFIRM-PATCH"))
        result = BuiltinCommandPlugin._matches_strict_confirmation("wrong-token", ctx)
        self.assertIsNone(result)

    def test_action_strict_match(self) -> None:
        ctx = _make_context(pending_action=self._make_action_with_token("CONFIRM-ACTION"))
        result = BuiltinCommandPlugin._matches_strict_confirmation("confirm-action", ctx)
        self.assertEqual(result, "action")

    def test_action_strict_no_match(self) -> None:
        ctx = _make_context(pending_action=self._make_action_with_token("CONFIRM-ACTION"))
        result = BuiltinCommandPlugin._matches_strict_confirmation("nope", ctx)
        self.assertIsNone(result)

    def test_no_pending_returns_none(self) -> None:
        ctx = _make_context()
        result = BuiltinCommandPlugin._matches_strict_confirmation("anything", ctx)
        self.assertIsNone(result)

    def test_non_strict_patch_policy_skipped(self) -> None:
        patch_ = PendingPatch(
            changes=(ProposedFileChange(path="f.py", content="x", language="python"),),
            confirmation_policy="confirm",
            confirmation_token="token",
        )
        ctx = _make_context(pending_patch=patch_)
        result = BuiltinCommandPlugin._matches_strict_confirmation("token", ctx)
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# _synthetic_job_approval_id
# ---------------------------------------------------------------------------


class TestSyntheticJobApprovalId(unittest.TestCase):
    def _action_with_origin(self, origin: str) -> PendingAction:
        return PendingAction(
            description="d",
            argv=["ls"],
            cwd="/tmp",
            requires_confirmation=False,
            origin=origin,
        )

    def test_returns_job_id_from_agent_runtime_origin(self) -> None:
        action = self._action_with_origin("agent_runtime:job-abc123")
        result = BuiltinCommandPlugin._synthetic_job_approval_id(action)
        self.assertEqual(result, "job-abc123")

    def test_returns_empty_for_non_agent_runtime_origin(self) -> None:
        action = self._action_with_origin("other:something")
        result = BuiltinCommandPlugin._synthetic_job_approval_id(action)
        self.assertEqual(result, "")

    def test_returns_empty_for_none_action(self) -> None:
        result = BuiltinCommandPlugin._synthetic_job_approval_id(None)
        self.assertEqual(result, "")

    def test_returns_empty_for_empty_origin(self) -> None:
        action = self._action_with_origin("")
        result = BuiltinCommandPlugin._synthetic_job_approval_id(action)
        self.assertEqual(result, "")

    def test_strips_whitespace_from_job_id(self) -> None:
        action = self._action_with_origin("agent_runtime:  job-xyz  ")
        result = BuiltinCommandPlugin._synthetic_job_approval_id(action)
        self.assertEqual(result, "job-xyz")


# ---------------------------------------------------------------------------
# _task_status_line
# ---------------------------------------------------------------------------


class TestTaskStatusLine(unittest.TestCase):
    def test_returns_sin_estado_when_no_task(self) -> None:
        ctx = _make_context(last_task_state=None)
        result = BuiltinCommandPlugin._task_status_line(ctx)
        self.assertEqual(result, "sin estado reciente")

    def test_renders_status_step_iteration(self) -> None:
        state = TaskRuntimeState(status="running", current_step="review", loop_iteration=3)
        ctx = _make_context(last_task_state=state)
        result = BuiltinCommandPlugin._task_status_line(ctx)
        self.assertIn("running", result)
        self.assertIn("review", result)
        self.assertIn("3", result)


# ---------------------------------------------------------------------------
# _runtime_status_line
# ---------------------------------------------------------------------------


class TestRuntimeStatusLine(unittest.TestCase):
    def test_returns_no_disponible_for_none(self) -> None:
        result = BuiltinCommandPlugin._runtime_status_line(None)
        self.assertEqual(result, "no disponible")

    def test_renders_snapshot_fields(self) -> None:
        snapshot = MagicMock()
        snapshot.active_job_id = "job-abc123456789"
        snapshot.queued_count = 2
        snapshot.running_count = 1
        snapshot.blocked_count = 0
        snapshot.completed_count = 5
        snapshot.last_error = ""
        result = BuiltinCommandPlugin._runtime_status_line(snapshot)
        self.assertIn("active=job-abc12345", result)
        self.assertIn("queued=2", result)
        self.assertIn("running=1", result)
        self.assertIn("completed=5", result)

    def test_includes_error_when_present(self) -> None:
        snapshot = MagicMock()
        snapshot.active_job_id = None
        snapshot.queued_count = 0
        snapshot.running_count = 0
        snapshot.blocked_count = 0
        snapshot.completed_count = 0
        snapshot.last_error = "algo salio mal"
        result = BuiltinCommandPlugin._runtime_status_line(snapshot)
        self.assertIn("error=", result)
        self.assertIn("algo salio", result)

    def test_no_error_field_when_empty(self) -> None:
        snapshot = MagicMock()
        snapshot.active_job_id = None
        snapshot.queued_count = 0
        snapshot.running_count = 0
        snapshot.blocked_count = 0
        snapshot.completed_count = 0
        snapshot.last_error = ""
        result = BuiltinCommandPlugin._runtime_status_line(snapshot)
        self.assertNotIn("error=", result)


# ---------------------------------------------------------------------------
# _runtime_operator_panel
# ---------------------------------------------------------------------------


class TestRuntimeOperatorPanel(unittest.TestCase):
    def test_returns_empty_list_when_no_snapshot(self) -> None:
        result = BuiltinCommandPlugin._runtime_operator_panel(None)
        self.assertEqual(result, [])

    def test_returns_empty_list_when_no_active_job(self) -> None:
        snapshot = MagicMock()
        snapshot.active_job_id = ""
        result = BuiltinCommandPlugin._runtime_operator_panel(snapshot)
        self.assertEqual(result, [])

    def test_renders_active_job_info(self) -> None:
        snapshot = MagicMock()
        snapshot.active_job_id = "job-abc123456789"
        snapshot.active_status = "running"
        snapshot.active_phase = "planning"
        snapshot.active_objective = "analizar el repositorio"
        snapshot.active_plan = ["leer archivos", "analizar"]
        snapshot.next_action = "ejecutar"
        snapshot.last_event = "file_read"
        snapshot.files_read = ["a.py"]
        snapshot.files_modified = []
        snapshot.tests_run = []
        snapshot.validation_status = ""
        snapshot.pending_approvals_count = 0
        snapshot.artifacts_path = ""
        lines = BuiltinCommandPlugin._runtime_operator_panel(snapshot)
        self.assertTrue(any("job-abc12345" in line for line in lines))
        self.assertTrue(any("running" in line for line in lines))
        self.assertTrue(any("analizar el repositorio" in line for line in lines))

    def test_includes_files_read(self) -> None:
        snapshot = MagicMock()
        snapshot.active_job_id = "job-xyz"
        snapshot.active_status = "running"
        snapshot.active_phase = "reading"
        snapshot.active_objective = "objetivo"
        snapshot.active_plan = []
        snapshot.next_action = None
        snapshot.last_event = None
        snapshot.files_read = ["modulo.py", "otro.py"]
        snapshot.files_modified = []
        snapshot.tests_run = []
        snapshot.validation_status = None
        snapshot.pending_approvals_count = 1
        snapshot.artifacts_path = None
        lines = BuiltinCommandPlugin._runtime_operator_panel(snapshot)
        self.assertTrue(any("modulo.py" in line for line in lines))


# ---------------------------------------------------------------------------
# _runtime_agent_detail
# ---------------------------------------------------------------------------


class TestRuntimeAgentDetail(unittest.TestCase):
    def test_returns_default_when_no_runtime(self) -> None:
        ctx = _make_context(agent_runtime=None)
        result = BuiltinCommandPlugin._runtime_agent_detail(ctx)
        self.assertEqual(result, "auto=0, decision=none")

    def test_counts_autonomous_jobs(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = None
        job1 = MagicMock()
        job1.autonomous = True
        job2 = MagicMock()
        job2.autonomous = False
        runtime.list_jobs.return_value = [job1, job2]
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._runtime_agent_detail(ctx)
        self.assertIn("auto=1", result)

    def test_reads_decision_from_active_job(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-active"
        active_job = MagicMock()
        active_job.artifacts = {"last_decision": {"status": "continue"}}
        active_job.autonomous = True
        runtime.list_jobs.return_value = [active_job]
        runtime.get_job.return_value = active_job
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._runtime_agent_detail(ctx)
        self.assertIn("decision=continue", result)

    def test_handles_missing_job_gracefully(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-gone"
        runtime.list_jobs.return_value = []
        runtime.get_job.side_effect = FileNotFoundError
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._runtime_agent_detail(ctx)
        self.assertIn("decision=unavailable", result)


# ---------------------------------------------------------------------------
# _resolve_job
# ---------------------------------------------------------------------------


class TestResolveJob(unittest.TestCase):
    def test_raises_value_error_when_no_runtime(self) -> None:
        ctx = _make_context(agent_runtime=None)
        with self.assertRaises(ValueError):
            BuiltinCommandPlugin._resolve_job("job-123", ctx)

    def test_resolves_exact_id(self) -> None:
        runtime = MagicMock()
        job = MagicMock()
        job.job_id = "job-abc"
        runtime.get_job.return_value = job
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._resolve_job("job-abc", ctx)
        self.assertIs(result, job)

    def test_resolves_prefix_match(self) -> None:
        runtime = MagicMock()
        runtime.get_job.side_effect = FileNotFoundError
        job = MagicMock()
        job.job_id = "job-abc123"
        runtime.list_jobs.return_value = [job]
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._resolve_job("job-abc", ctx)
        self.assertIs(result, job)

    def test_raises_for_ambiguous_prefix(self) -> None:
        runtime = MagicMock()
        runtime.get_job.side_effect = FileNotFoundError
        job1 = MagicMock()
        job1.job_id = "job-abc1"
        job2 = MagicMock()
        job2.job_id = "job-abc2"
        runtime.list_jobs.return_value = [job1, job2]
        ctx = _make_context(agent_runtime=runtime)
        with self.assertRaises(ValueError):
            BuiltinCommandPlugin._resolve_job("job-abc", ctx)


# ---------------------------------------------------------------------------
# _risk_status_line
# ---------------------------------------------------------------------------


class TestRiskStatusLine(unittest.TestCase):
    def test_returns_ninguno_for_none_profile(self) -> None:
        result = BuiltinCommandPlugin._risk_status_line(None)
        self.assertEqual(result, "ninguno")

    def test_returns_ninguno_for_empty_scores(self) -> None:
        profile = MagicMock()
        profile.module_risk_scores = {}
        result = BuiltinCommandPlugin._risk_status_line(profile)
        self.assertEqual(result, "ninguno")

    def test_renders_top_two_risks(self) -> None:
        profile = MagicMock()
        profile.module_risk_scores = {
            "chatbot/core.py": 0.90,
            "chatbot/router.py": 0.75,
            "chatbot/storage.py": 0.60,
        }
        result = BuiltinCommandPlugin._risk_status_line(profile)
        self.assertIn("chatbot/core.py", result)
        self.assertIn("chatbot/router.py", result)
        self.assertNotIn("chatbot/storage.py", result)

    def test_sorts_by_descending_score(self) -> None:
        profile = MagicMock()
        profile.module_risk_scores = {
            "low.py": 0.20,
            "high.py": 0.95,
        }
        result = BuiltinCommandPlugin._risk_status_line(profile)
        high_pos = result.index("high.py")
        low_pos = result.index("low.py")
        self.assertLess(high_pos, low_pos)


# ---------------------------------------------------------------------------
# _pending_patch_for_context
# ---------------------------------------------------------------------------


class TestPendingPatchForContext(unittest.TestCase):
    def _make_patch(self) -> PendingPatch:
        return PendingPatch(changes=(ProposedFileChange(path="a.py", content="x", language="python"),))

    def test_returns_session_patch_when_present(self) -> None:
        patch_ = self._make_patch()
        ctx = _make_context(pending_patch=patch_)
        result_patch, source = BuiltinCommandPlugin._pending_patch_for_context(ctx)
        self.assertIs(result_patch, patch_)
        self.assertEqual(source, "sesion")

    def test_returns_none_when_no_pending_patch_and_no_runtime(self) -> None:
        ctx = _make_context(agent_runtime=None)
        result_patch, source = BuiltinCommandPlugin._pending_patch_for_context(ctx)
        self.assertIsNone(result_patch)
        self.assertEqual(source, "")

    def test_returns_none_when_runtime_has_no_active_job(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = None
        ctx = _make_context(agent_runtime=runtime)
        result_patch, source = BuiltinCommandPlugin._pending_patch_for_context(ctx)
        self.assertIsNone(result_patch)
        self.assertEqual(source, "")

    def test_returns_none_when_job_not_found(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-gone"
        runtime.get_job.side_effect = FileNotFoundError
        ctx = _make_context(agent_runtime=runtime)
        result_patch, source = BuiltinCommandPlugin._pending_patch_for_context(ctx)
        self.assertIsNone(result_patch)


# ---------------------------------------------------------------------------
# _active_job_waiting_for_user
# ---------------------------------------------------------------------------


class TestActiveJobWaitingForUser(unittest.TestCase):
    def test_returns_none_when_no_runtime(self) -> None:
        ctx = _make_context(agent_runtime=None)
        result = BuiltinCommandPlugin._active_job_waiting_for_user(ctx)
        self.assertIsNone(result)

    def test_returns_none_when_no_active_job(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = None
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._active_job_waiting_for_user(ctx)
        self.assertIsNone(result)

    def test_returns_job_when_awaiting_approval(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-1"
        job = MagicMock()
        job.status = "awaiting_approval"
        job.requires_approval = False
        job.pending_patch = None
        runtime.get_job.return_value = job
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._active_job_waiting_for_user(ctx)
        self.assertIs(result, job)

    def test_returns_job_when_requires_approval(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-2"
        job = MagicMock()
        job.status = "running"
        job.requires_approval = True
        job.pending_patch = None
        runtime.get_job.return_value = job
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._active_job_waiting_for_user(ctx)
        self.assertIs(result, job)

    def test_returns_none_when_job_not_waiting(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-3"
        job = MagicMock()
        job.status = "running"
        job.requires_approval = False
        job.pending_patch = None
        runtime.get_job.return_value = job
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._active_job_waiting_for_user(ctx)
        self.assertIsNone(result)

    def test_returns_none_when_job_not_found(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = "job-gone"
        runtime.get_job.side_effect = FileNotFoundError
        ctx = _make_context(agent_runtime=runtime)
        result = BuiltinCommandPlugin._active_job_waiting_for_user(ctx)
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# _ollama_status
# ---------------------------------------------------------------------------


class TestOllamaStatus(unittest.TestCase):
    @patch("nexo.commands.builtin.requests.get")
    def test_returns_active_with_models(self, mock_get) -> None:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"models": [{"name": "llama3"}, {"name": "mistral"}]}
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://localhost:11434"}):
            result = BuiltinCommandPlugin._ollama_status()
        self.assertIn("activo", result)
        self.assertIn("llama3", result)
        self.assertIn("mistral", result)

    @patch("nexo.commands.builtin.requests.get")
    def test_returns_active_with_no_models(self, mock_get) -> None:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"models": []}
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp
        result = BuiltinCommandPlugin._ollama_status()
        self.assertIn("ninguno", result)

    @patch("nexo.commands.builtin.requests.get")
    def test_returns_error_on_connection_failure(self, mock_get) -> None:
        import requests as req

        mock_get.side_effect = req.ConnectionError("refused")
        result = BuiltinCommandPlugin._ollama_status()
        self.assertIn("sin respuesta", result)
        self.assertIn("ConnectionError", result)

    @patch("nexo.commands.builtin.requests.get")
    def test_handles_non_list_models_response(self, mock_get) -> None:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"models": "not_a_list"}
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp
        result = BuiltinCommandPlugin._ollama_status()
        self.assertIn("activo", result)
        self.assertIn("pero la respuesta", result)


# ---------------------------------------------------------------------------
# _cloud_status
# ---------------------------------------------------------------------------


class TestCloudStatus(unittest.TestCase):
    def setUp(self) -> None:
        # _cloud_status() falls back to the real, on-disk credential store
        # (chatbot.credentials.default_credential_store) when no env var is
        # set. Without isolating NEXO_CREDENTIALS_FILE to an empty temp path,
        # these assertions depend on whatever the developer machine happens to
        # have stored there (e.g. a leftover key from a manual `/keys set`
        # probe), which is not hermetic. Mirrors the isolation pattern used in
        # tests/test_credentials.py.
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        creds_patch = patch.dict(
            os.environ,
            {"NEXO_CREDENTIALS_FILE": str(Path(self._tmp.name) / "credentials.json")},
        )
        creds_patch.start()
        self.addCleanup(creds_patch.stop)

    def test_returns_sin_credenciales_when_none_set(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENAI_API_KEY", None)
            os.environ.pop("ANTHROPIC_API_KEY", None)
            result = BuiltinCommandPlugin._cloud_status()
        self.assertIn("sin credenciales", result)

    def test_detects_openai_key(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test123"}):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            result = BuiltinCommandPlugin._cloud_status()
        self.assertIn("OPENAI_API_KEY", result)
        self.assertIn("detectadas", result)

    def test_detects_anthropic_key(self) -> None:
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"}):
            os.environ.pop("OPENAI_API_KEY", None)
            result = BuiltinCommandPlugin._cloud_status()
        self.assertIn("ANTHROPIC_API_KEY", result)

    def test_ignores_empty_openai_key(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": "   "}):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            result = BuiltinCommandPlugin._cloud_status()
        self.assertIn("sin credenciales", result)


# ---------------------------------------------------------------------------
# _plugin_status
# ---------------------------------------------------------------------------


class TestPluginStatus(unittest.TestCase):
    def test_returns_sin_errores_for_empty_diagnostics(self) -> None:
        result = BuiltinCommandPlugin._plugin_status(())
        self.assertEqual(result, "sin errores")

    def test_reports_quarantined_count(self) -> None:
        diags = ("plugin_a en cuarentena: error", "plugin_b en cuarentena: fallo")
        result = BuiltinCommandPlugin._plugin_status(diags)
        self.assertIn("cuarentena", result.lower())
        self.assertIn("2", result)

    def test_reports_warnings_when_no_quarantine(self) -> None:
        diags = ("advertencia en plugin_x", "otro aviso")
        result = BuiltinCommandPlugin._plugin_status(diags)
        self.assertIn("advertencia", result.lower())
        self.assertIn("2", result)


# ---------------------------------------------------------------------------
# _help_text
# ---------------------------------------------------------------------------


class TestHelpText(unittest.TestCase):
    def test_returns_non_empty_string(self) -> None:
        result = BuiltinCommandPlugin._help_text()
        self.assertTrue(result.strip())

    def test_includes_key_commands(self) -> None:
        result = BuiltinCommandPlugin._help_text()
        self.assertIn("/status", result)
        self.assertIn("/cancel", result)
        self.assertIn("/approve", result)
        self.assertIn("/doctor", result)
        self.assertIn("/license", result)
        self.assertIn("/plugins", result)
        self.assertIn("/worktrees", result)

    def test_includes_usage_examples(self) -> None:
        result = BuiltinCommandPlugin._help_text()
        self.assertIn("Nexo", result)


# ---------------------------------------------------------------------------
# /license
# ---------------------------------------------------------------------------


class TestLicenseCommand(unittest.TestCase):
    @patch("nexo.commands.license_commands.default_license_service")
    def test_license_status_renders_local_snapshot(self, service_factory) -> None:
        service = MagicMock()
        service.status.return_value = _Snapshot(
            {
                "status": "active",
                "effective_edition": "professional",
                "edition": "professional",
                "source": "stored",
                "local_first": True,
                "degraded_to_free": False,
                "entitlements": {
                    "features": {"cli": True, "commercial_use": True},
                    "limits": {"max_parallel_missions": 4},
                },
                "messages": [],
            }
        )
        service_factory.return_value = service

        result = PLUGIN.handle("/license status", _make_context())

        self.assertTrue(result.handled)
        self.assertIn("Licencia local", result.user_message or "")
        self.assertIn("professional", result.user_message or "")
        service.status.assert_called_once()

    @patch("nexo.commands.license_commands.default_license_service")
    def test_license_clear_requires_confirmation_token(self, service_factory) -> None:
        service = MagicMock()
        service.clear_license.side_effect = ValueError("confirmacion requerida: CONFIRM-CLEAR-LICENSE")
        service_factory.return_value = service

        result = PLUGIN.handle("/license clear", _make_context())

        self.assertTrue(result.handled)
        self.assertIn("CONFIRM-CLEAR-LICENSE", result.user_message or "")
        service.clear_license.assert_called_once_with("")

    @patch("nexo.commands.license_commands.default_license_service")
    def test_license_activation_renders_fingerprint(self, service_factory) -> None:
        service = MagicMock()
        service.activation_request.return_value = {
            "schema": "nexo.activation_request",
            "version": "1.0",
            "installation_id_sha256": "a" * 64,
            "binding_field": "installation_id_sha256",
        }
        service_factory.return_value = service

        result = PLUGIN.handle("/license activation", _make_context())

        self.assertTrue(result.handled)
        self.assertIn("Activacion offline", result.user_message or "")
        self.assertIn("a" * 64, result.user_message or "")
        service.activation_request.assert_called_once()

    def test_license_import_missing_file_is_clear(self) -> None:
        result = PLUGIN.handle("/license import C:/ruta/que/no/existe/license.json", _make_context())

        self.assertTrue(result.handled)
        self.assertIn("No encontre el archivo", result.user_message or "")


# ---------------------------------------------------------------------------
# /plugins
# ---------------------------------------------------------------------------


class TestPluginsCommand(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"plugins-command-{uuid4().hex}"
        plugin_dir = self.root / "chatbot_plugins"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        (plugin_dir / "hello.py").write_text(
            (
                "from nexo.commands.base import CommandPlugin, CommandResult\n\n"
                "MANIFEST = {'name': 'hello', 'version': '1.0.0', 'description': 'Hello', "
                "'author': 'tests', 'commands': ['/hello']}\n"
                "class HelloPlugin(CommandPlugin):\n"
                "    def handle(self, user_input, context):\n"
                "        return CommandResult(handled=False)\n"
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_plugins_command_lists_static_catalog(self) -> None:
        project_context = MagicMock()
        project_context.root_path = self.root
        result = PLUGIN.handle("/plugins", _make_context(project_context=project_context))

        self.assertTrue(result.handled)
        self.assertIn("Plugins locales", result.user_message or "")
        self.assertIn("hello", result.user_message or "")
        self.assertIn("discovered_disabled", result.user_message or "")


# ---------------------------------------------------------------------------
# /worktrees
# ---------------------------------------------------------------------------


class TestWorktreesCommand(unittest.TestCase):
    def _project_context(self) -> MagicMock:
        workspace_root = Path(__file__).resolve().parents[1]
        project_context = MagicMock()
        project_context.root_path = workspace_root / ".test_tmp" / f"worktrees-command-{uuid4().hex}"
        return project_context

    @patch("nexo.git_workflow.GitReader.worktrees_payload")
    def test_worktrees_command_lists_local_snapshot(self, worktrees_payload) -> None:
        worktrees_payload.return_value = {
            "schema": "nexo.git_worktrees",
            "version": "1.0",
            "local_only": True,
            "read_only": True,
            "worktrees": [
                {
                    "path": "C:/repo",
                    "head": "abc123",
                    "branch": "main",
                    "detached": False,
                    "bare": False,
                    "current": True,
                },
                {
                    "path": "C:/repo-feature",
                    "head": "def456",
                    "branch": "feature/x",
                    "detached": False,
                    "bare": False,
                    "current": False,
                },
            ],
            "summary": {"total": 2, "current": 1, "detached": 0, "bare": 0},
        }
        project_context = MagicMock()
        project_context.root_path = Path("C:/repo")

        result = PLUGIN.handle("/worktrees", _make_context(project_context=project_context))

        self.assertTrue(result.handled)
        self.assertIn("Worktrees Git locales", result.user_message or "")
        self.assertIn("main", result.user_message or "")
        self.assertIn("feature/x", result.user_message or "")
        worktrees_payload.assert_called_once()

    def test_worktrees_create_prepares_strict_pending_action(self) -> None:
        result = PLUGIN.handle("/worktrees create feature/x", _make_context(project_context=self._project_context()))

        self.assertTrue(result.handled)
        self.assertIsNotNone(result.pending_action)
        assert result.pending_action is not None
        self.assertEqual(result.pending_action.argv[:5], ["git", "worktree", "add", "-b", "feature/x"])
        self.assertEqual(result.pending_action.confirmation_policy, "confirm_strict")
        self.assertEqual(result.pending_action.confirmation_token, "git worktree")
        self.assertIn("pendiente de confirmacion estricta", result.user_message or "")
        self.assertIn("name: feature-x", result.user_message or "")
        self.assertIn("artifacts.worktree.name='feature-x'", result.user_message or "")

    def test_worktrees_remove_prepares_strict_pending_action(self) -> None:
        result = PLUGIN.handle("/worktrees remove feature/x", _make_context(project_context=self._project_context()))

        self.assertTrue(result.handled)
        self.assertIsNotNone(result.pending_action)
        assert result.pending_action is not None
        self.assertEqual(result.pending_action.argv[:3], ["git", "worktree", "remove"])
        self.assertEqual(result.pending_action.confirmation_policy, "confirm_strict")
        self.assertEqual(result.pending_action.confirmation_token, "git worktree")

    def test_worktrees_create_rejects_unsafe_branch(self) -> None:
        result = PLUGIN.handle("/worktrees create ../escape", _make_context(project_context=self._project_context()))

        self.assertTrue(result.handled)
        self.assertIsNone(result.pending_action)
        self.assertIn("No pude preparar", result.user_message or "")


# ---------------------------------------------------------------------------
# _dream_status_summary
# ---------------------------------------------------------------------------


class TestDreamStatusSummary(unittest.TestCase):
    def test_returns_sin_diagnostico_for_none(self) -> None:
        result = BuiltinCommandPlugin._dream_status_summary(None)
        self.assertEqual(result, "sin diagnostico")

    def test_returns_sin_diagnostico_for_empty_dict(self) -> None:
        result = BuiltinCommandPlugin._dream_status_summary({})
        self.assertEqual(result, "sin diagnostico")

    def test_renders_due_true(self) -> None:
        result = BuiltinCommandPlugin._dream_status_summary({"due": True, "reasons": ["turns"]})
        self.assertIn("due=si", result)
        self.assertIn("turns", result)

    def test_renders_due_false(self) -> None:
        result = BuiltinCommandPlugin._dream_status_summary({"due": False, "reasons": []})
        self.assertIn("due=no", result)
        self.assertIn("ninguno", result)

    def test_renders_multiple_reasons(self) -> None:
        result = BuiltinCommandPlugin._dream_status_summary({"due": True, "reasons": ["turns", "idle"]})
        self.assertIn("turns", result)
        self.assertIn("idle", result)


# ---------------------------------------------------------------------------
# _dream_status (static method)
# ---------------------------------------------------------------------------


class TestDreamStatusCommand(unittest.TestCase):
    def test_renders_all_fields(self) -> None:
        status = {
            "due": True,
            "reasons": ["turns"],
            "last_dream_at": "2026-01-01T00:00:00",
            "last_dream_turn": 5,
            "turn_interval": 10,
            "interval_seconds": 14400,
            "turns_until_due": 0,
            "seconds_until_due": 120,
            "dream_file": "/data/dream.md",
            "meta_reflection_file": "/data/meta.md",
        }
        ctx = _make_context(dream_status=status)
        result = BuiltinCommandPlugin._dream_status(ctx)
        self.assertTrue(result.handled)
        self.assertIn("Due ahora: si", result.user_message)
        self.assertIn("turns", result.user_message)
        self.assertIn("120s", result.user_message)
        self.assertIn("/data/dream.md", result.user_message)

    def test_handles_no_due_status(self) -> None:
        status = {
            "due": False,
            "reasons": [],
            "last_dream_at": None,
            "last_dream_turn": 0,
            "turn_interval": 10,
            "interval_seconds": 14400,
            "turns_until_due": 5,
            "seconds_until_due": None,
            "dream_file": "",
            "meta_reflection_file": "",
        }
        ctx = _make_context(dream_status=status)
        result = BuiltinCommandPlugin._dream_status(ctx)
        self.assertTrue(result.handled)
        self.assertIn("Due ahora: no", result.user_message)
        self.assertIn("n/a", result.user_message)

    def test_empty_dream_status_dict(self) -> None:
        ctx = _make_context(dream_status={})
        result = BuiltinCommandPlugin._dream_status(ctx)
        self.assertTrue(result.handled)
        self.assertIn("Due ahora", result.user_message)


# ---------------------------------------------------------------------------
# LocalCommandHandler internals
# ---------------------------------------------------------------------------


class TestLocalCommandHandlerCommandName(unittest.TestCase):
    def test_extracts_command_with_slash(self) -> None:
        result = LocalCommandHandler._command_name("/status")
        self.assertEqual(result, "/status")

    def test_extracts_base_command_ignoring_args(self) -> None:
        result = LocalCommandHandler._command_name("/job abc")
        self.assertEqual(result, "/job")

    def test_returns_empty_for_non_command(self) -> None:
        result = LocalCommandHandler._command_name("hola")
        self.assertEqual(result, "")

    def test_returns_empty_for_empty_string(self) -> None:
        result = LocalCommandHandler._command_name("")
        self.assertEqual(result, "")


class TestLocalCommandHandlerIsHiddenCommand(unittest.TestCase):
    def _handler(self) -> LocalCommandHandler:
        return LocalCommandHandler()

    def test_public_command_is_not_hidden(self) -> None:
        handler = self._handler()
        self.assertFalse(handler._is_hidden_command("/status"))

    def test_slash_cancel_not_hidden(self) -> None:
        handler = self._handler()
        self.assertFalse(handler._is_hidden_command("/cancel"))

    def test_slash_approve_not_hidden(self) -> None:
        handler = self._handler()
        self.assertFalse(handler._is_hidden_command("/approve"))

    def test_non_command_input_not_hidden(self) -> None:
        handler = self._handler()
        self.assertFalse(handler._is_hidden_command("hola mundo"))

    def test_legacy_command_is_hidden(self) -> None:
        handler = self._handler()
        self.assertTrue(handler._is_hidden_command("/jobs"))

    def test_legacy_inventory_command_is_hidden(self) -> None:
        handler = self._handler()
        self.assertTrue(handler._is_hidden_command("/inventory"))


class TestLocalCommandHandlerInit(unittest.TestCase):
    def test_default_includes_builtin_plugin(self) -> None:
        handler = LocalCommandHandler()
        self.assertTrue(any(isinstance(p, BuiltinCommandPlugin) for p in handler.plugins))

    def test_load_errors_defaults_to_empty(self) -> None:
        handler = LocalCommandHandler()
        self.assertEqual(handler.load_errors, ())

    def test_extra_plugins_are_appended(self) -> None:
        extra = MagicMock()
        extra.handle.return_value = CommandResult(handled=False)
        handler = LocalCommandHandler(plugins=[extra])
        self.assertIn(extra, handler.plugins)


class TestBuiltinPluginHandleNotHandled(unittest.TestCase):
    def test_unrecognized_input_returns_not_handled(self) -> None:
        ctx = _make_context()
        result = PLUGIN.handle("mensaje normal sin slash", ctx)
        self.assertFalse(result.handled)

    def test_help_command_handled(self) -> None:
        ctx = _make_context()
        result = PLUGIN.handle("/help", ctx)
        self.assertTrue(result.handled)
        self.assertIsNotNone(result.user_message)

    def test_effort_query_without_level(self) -> None:
        ctx = _make_context(reasoning_effort_override="medium")
        result = PLUGIN.handle("/effort", ctx)
        self.assertTrue(result.handled)
        self.assertIn("medium", result.user_message or "")

    def test_effort_valid_level(self) -> None:
        ctx = _make_context()
        result = PLUGIN.handle("/effort high", ctx)
        self.assertTrue(result.handled)
        self.assertEqual(result.reasoning_effort_override, "high")

    def test_effort_invalid_level(self) -> None:
        ctx = _make_context()
        result = PLUGIN.handle("/effort ultramax", ctx)
        self.assertTrue(result.handled)
        self.assertIn("invalido", result.user_message or "")

    def test_cancel_no_pending(self) -> None:
        ctx = _make_context(agent_runtime=None)
        result = PLUGIN.handle("/cancel", ctx)
        self.assertTrue(result.handled)

    def test_cancel_clears_pending_action(self) -> None:
        action = MagicMock(spec=PendingAction)
        action.confirmation_policy = "confirm"
        action.confirmation_token = ""
        ctx = _make_context(pending_action=action)
        result = PLUGIN.handle("/cancel", ctx)
        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_action)

    def test_deny_clears_pending_action(self) -> None:
        action = MagicMock(spec=PendingAction)
        action.confirmation_policy = "confirm"
        action.confirmation_token = ""
        ctx = _make_context(pending_action=action)
        result = PLUGIN.handle("/deny", ctx)
        self.assertTrue(result.handled)
        self.assertTrue(result.clear_pending_action)

    def test_deny_cloud_alias_is_handled(self) -> None:
        ctx = _make_context(agent_runtime=None)
        result = PLUGIN.handle("/deny-cloud", ctx)
        self.assertTrue(result.handled)

    def test_approve_no_pending_no_jobs(self) -> None:
        runtime = MagicMock()
        runtime.active_job_id = None
        runtime.pending_approvals.return_value = ()
        ctx = _make_context(agent_runtime=runtime)
        result = PLUGIN.handle("/approve", ctx)
        self.assertTrue(result.handled)
        self.assertIn("pendiente", result.user_message or "")


if __name__ == "__main__":
    unittest.main()
