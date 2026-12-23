from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# chatbot/memory.py
# ---------------------------------------------------------------------------


class TestConversationMemorySummarize(unittest.TestCase):
    def _make_memory(self, max_chars: int = 500):
        from nexo.memory import ConversationMemory

        return ConversationMemory(max_messages=100, summary_max_chars=max_chars)

    def test_long_content_truncated_in_summarize(self) -> None:
        memory = self._make_memory()
        long_content = "x" * 300
        result = memory._summarize_chunk([{"role": "user", "content": long_content}])
        self.assertIn("...", result)

    def test_merge_summary_within_limit(self) -> None:
        memory = self._make_memory(max_chars=500)
        result = memory._merge_summary("current", "new")
        self.assertIn("current", result)
        self.assertIn("new", result)

    def test_merge_summary_exceeds_limit_truncated(self) -> None:
        memory = self._make_memory(max_chars=10)
        long_current = "x" * 200
        long_new = "y" * 200
        result = memory._merge_summary(long_current, long_new)
        self.assertTrue(result.startswith("..."))


# ---------------------------------------------------------------------------
# chatbot/model_caller.py (additional gaps)
# ---------------------------------------------------------------------------


class TestModelCallerProfileStatusOk(unittest.TestCase):
    def _make_caller(self):
        from nexo.model_caller import ModelCaller

        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        settings = MagicMock()
        settings.request_timeout_seconds = 120
        registry = MagicMock()
        registry.local_default = MagicMock()
        registry.local_fast = MagicMock()
        registry.cloud_fallback = MagicMock()
        logger = MagicMock()
        return ModelCaller(client=client, settings=settings, model_registry=registry, activity_logger=logger)

    def test_openai_profile_runtime_ready_returns_ok(self) -> None:
        caller = self._make_caller()
        profile = MagicMock()
        profile.provider = "openai"
        profile.model = "gpt-4"
        profile.is_configured.return_value = True
        profile.runtime_ready.return_value = True
        result = caller._profile_status("cloud_fallback", profile, None)
        self.assertIn("[ok]", result)


# ---------------------------------------------------------------------------
# chatbot/ollama_client.py (additional gaps)
# ---------------------------------------------------------------------------


class TestOllamaStreamEmptyRawLine(unittest.TestCase):
    def test_empty_raw_line_skipped_in_stream(self) -> None:
        from nexo.ollama_client import OllamaClient

        client = OllamaClient(base_url="http://localhost:11434", model="llama3")
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.iter_content.return_value = iter(
            [
                b"\n",
                (json.dumps({"message": {"content": "hello"}}) + "\n").encode(),
                b'{"done":true}\n',
            ]
        )
        collected: list[str] = []
        with patch("requests.post", return_value=resp):
            result = client.chat([{"role": "user", "content": "hi"}], stream_callback=collected.append)
        self.assertEqual(result, "hello")
        self.assertEqual(collected, ["hello"])


class TestOpenAIExtraHeaders(unittest.TestCase):
    def test_extra_headers_applied(self) -> None:
        from nexo.ollama_client import OpenAICompatibleClient

        client = OpenAICompatibleClient(base_url="http://api.example.com", api_key_env="OPENAI_KEY")
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        captured_headers: dict = {}

        def fake_post(url, json=None, headers=None, timeout=None, allow_redirects=None, stream=False):
            assert allow_redirects is False  # A14: inferencia no sigue redirecciones
            assert stream is False
            captured_headers.update(headers or {})
            return resp

        with patch.dict(os.environ, {"OPENAI_KEY": "sk-test"}):
            with patch("requests.post", side_effect=fake_post):
                result = client.chat(
                    [{"role": "user", "content": "hi"}],
                    "gpt-4",
                    extra_headers={"X-Cache-Tag": "abc123"},
                )
        self.assertEqual(result, "ok")
        self.assertIn("X-Cache-Tag", captured_headers)


# ---------------------------------------------------------------------------
# chatbot/post_patch.py
# ---------------------------------------------------------------------------


class TestPostPatchVerifyFail(unittest.TestCase):
    def test_verify_returns_fail_when_tests_fail(self) -> None:
        from nexo.post_patch import PostPatchVerifier

        shell_runner = MagicMock()
        action = MagicMock()
        action.argv = ["pytest"]
        action.requires_confirmation = False
        action.confirmation_policy = "auto_approve"
        shell_runner.prepare_internal_test_action.return_value = action
        result_mock = MagicMock()
        result_mock.returncode = 1
        result_mock.render.return_value = "test output"
        result_mock.command_text = "pytest"
        shell_runner.execute.return_value = result_mock
        verifier = PostPatchVerifier(
            inventory=MagicMock(),
            validator=MagicMock(),
            shell_runner=shell_runner,
            activity_logger=MagicMock(),
        )
        verification = verifier._verify_semantic()
        self.assertEqual(verification.status, "FAIL")
        self.assertTrue(verification.attempted)


# ---------------------------------------------------------------------------
# chatbot/dream_scheduler.py
# ---------------------------------------------------------------------------


class TestDreamSchedulerInvalidTimestamp(unittest.TestCase):
    def test_invalid_timestamp_triggers_value_error(self) -> None:
        from nexo.dream_scheduler import DreamScheduler

        scheduler = DreamScheduler(turn_interval=5, interval_seconds=3600)
        result = scheduler.evaluate(
            turn_count=10,
            last_dream_turn=0,
            last_dream_at="not_a_valid_datetime",
        )
        self.assertIn("marca temporal invalida", result.reasons)
        self.assertEqual(result.seconds_until_due, 0)
        self.assertTrue(result.due)


# ---------------------------------------------------------------------------
# chatbot/mission_state.py
# ---------------------------------------------------------------------------


class TestMissionStateFromValue(unittest.TestCase):
    def test_invalid_state_raises(self) -> None:
        from nexo.mission_state import UnifiedMissionState

        with self.assertRaises(ValueError) as ctx:
            UnifiedMissionState.from_value("invalid_state_xyz")
        self.assertIn("Estado agentic invalido", str(ctx.exception))

    def test_valid_state_returns(self) -> None:
        from nexo.mission_state import UnifiedMissionState

        state = UnifiedMissionState.from_value("running")
        self.assertEqual(state, UnifiedMissionState.RUNNING)

    def test_legacy_alias_executing_maps_to_running(self) -> None:
        from nexo.mission_state import UnifiedMissionState

        state = UnifiedMissionState.from_value("executing")
        self.assertEqual(state, UnifiedMissionState.RUNNING)


class TestCanTransitionUnified(unittest.TestCase):
    def test_same_state_allowed(self) -> None:
        from nexo.mission_state import can_transition_unified

        self.assertTrue(can_transition_unified("running", "running"))

    def test_active_to_cancelled_allowed(self) -> None:
        from nexo.mission_state import can_transition_unified

        self.assertTrue(can_transition_unified("running", "cancelled"))

    def test_completed_to_running_denied(self) -> None:
        from nexo.mission_state import can_transition_unified

        self.assertFalse(can_transition_unified("completed", "running"))

    def test_queued_to_cancelled_via_active_states(self) -> None:
        from nexo.mission_state import can_transition_unified

        self.assertTrue(can_transition_unified("queued", "cancelled"))


# ---------------------------------------------------------------------------
# chatbot/safety_monitor.py
# ---------------------------------------------------------------------------


class TestSafetyMonitorInternalError(unittest.TestCase):
    def _make_monitor(self, logger=None):
        from nexo.risk_policy import ProjectRiskPolicy
        from nexo.safety_monitor import SafetyMonitor

        policy = ProjectRiskPolicy(
            project_root=Path("."),
            class_policies={},
        )
        return SafetyMonitor(risk_policy=policy, activity_logger=logger)

    def test_internal_error_returns_warn(self) -> None:
        monitor = self._make_monitor()
        monitor._credential_patterns = None  # type: ignore — will crash the loop
        result = monitor.scan("input", "response")
        self.assertEqual(result.escalation, "warn")
        self.assertIn("safety_monitor_internal_error", result.reasons)

    def test_activity_logger_raises_is_swallowed(self) -> None:
        logger = MagicMock()
        logger.warning.side_effect = RuntimeError("broken")
        monitor = self._make_monitor(logger=logger)
        monitor._credential_patterns = None  # type: ignore
        result = monitor.scan("input", "response")
        self.assertEqual(result.escalation, "warn")

    def test_env_reference_pattern_returns_true(self) -> None:
        monitor = self._make_monitor()
        response = "use os.getenv() to get the password"
        idx = response.index("password")
        result = monitor._looks_like_safe_env_reference(response, idx, idx + len("password"))
        self.assertTrue(result)


# ---------------------------------------------------------------------------
# chatbot/review_agent.py
# ---------------------------------------------------------------------------


class TestReviewAgentRevisionPenalty(unittest.TestCase):
    def test_score_revision_mode_with_requires_revision(self) -> None:
        from nexo.review_agent import ReviewAgent
        from nexo.validator import ValidationResult

        validation = ValidationResult(status="REVISE")
        score = ReviewAgent._score(
            validation=validation,
            patch=None,
            response="A" * 300,
            effective_mode="revision",
            route_reason="review",
        )
        # base=50, -10 (requires_revision), -5 (revision mode penalty), +3 (long response) = 38
        self.assertEqual(score, 38)

    def test_revision_mode_without_requires_revision_no_extra_penalty(self) -> None:
        from nexo.review_agent import ReviewAgent
        from nexo.validator import ValidationResult

        validation = ValidationResult(status="OK")
        score_revision = ReviewAgent._score(
            validation=validation,
            patch=None,
            response="A" * 300,
            effective_mode="revision",
            route_reason="review",
        )
        score_normal = ReviewAgent._score(
            validation=validation,
            patch=None,
            response="A" * 300,
            effective_mode="normal",
            route_reason="review",
        )
        self.assertEqual(score_revision, score_normal)


# ---------------------------------------------------------------------------
# chatbot/tools.py (specs property)
# ---------------------------------------------------------------------------


class TestAgentToolRegistrySpecs(unittest.TestCase):
    def test_specs_property_returns_tuple(self) -> None:
        from nexo.tools import AgentToolRegistry

        registry = AgentToolRegistry(
            project_context=MagicMock(),
            inventory=MagicMock(),
            patcher=MagicMock(),
            shell_runner=MagicMock(),
        )
        specs = registry.specs
        self.assertIsInstance(specs, tuple)
        self.assertGreater(len(specs), 0)


if __name__ == "__main__":
    unittest.main()
