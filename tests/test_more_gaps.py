from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# chatbot/replay.py
# ---------------------------------------------------------------------------


class TestTaskReplayEngine(unittest.TestCase):
    def _make_mock_run(self, raw_query="test query", gathered_context="ctx"):
        run = MagicMock()
        run.interpretation = MagicMock()
        run.interpretation.raw_query = raw_query
        run.gathered_context = gathered_context
        return run

    def test_store_with_none_pipeline_run_returns_none(self) -> None:
        from nexo.replay import TaskReplayEngine
        from nexo.validator import ValidationResult

        engine = TaskReplayEngine()
        result = engine.store(None, ValidationResult(status="OK"))
        self.assertIsNone(result)

    def test_store_with_no_issues_uses_status(self) -> None:
        from nexo.replay import TaskReplayEngine
        from nexo.validator import ValidationResult

        engine = TaskReplayEngine()
        run = self._make_mock_run()
        result = engine.store(run, ValidationResult(status="REVISE"))
        self.assertIsNotNone(result)
        self.assertIn("REVISE", result.issues)

    def test_has_record_initially_false(self) -> None:
        from nexo.replay import TaskReplayEngine

        engine = TaskReplayEngine()
        self.assertFalse(engine.has_record())

    def test_has_record_after_store(self) -> None:
        from nexo.replay import TaskReplayEngine
        from nexo.validator import ValidationResult

        engine = TaskReplayEngine()
        run = self._make_mock_run()
        engine.store(run, ValidationResult(status="REVISE"))
        self.assertTrue(engine.has_record())

    def test_clear_removes_record(self) -> None:
        from nexo.replay import TaskReplayEngine
        from nexo.validator import ValidationResult

        engine = TaskReplayEngine()
        run = self._make_mock_run()
        engine.store(run, ValidationResult(status="REVISE"))
        engine.clear()
        self.assertFalse(engine.has_record())
        self.assertIsNone(engine._record)


# ---------------------------------------------------------------------------
# chatbot/reporting.py
# ---------------------------------------------------------------------------


class TestReportGeneratorKinds(unittest.TestCase):
    def _make_generator(self, tmp_dir: Path):
        from nexo.reporting import ReportGenerator

        return ReportGenerator(data_dir=tmp_dir, workflow_store=None)

    def test_generate_client_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gen = self._make_generator(Path(tmp))
            result = gen.generate(kind="client-summary")
            content = result.read_text(encoding="utf-8")
            self.assertIn("Client Summary", content)

    def test_generate_changelog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gen = self._make_generator(Path(tmp))
            result = gen.generate(kind="changelog")
            content = result.read_text(encoding="utf-8")
            self.assertIn("Changelog", content)

    def test_generate_default_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gen = self._make_generator(Path(tmp))
            result = gen.generate(kind="progress")
            self.assertTrue(result.exists())


# ---------------------------------------------------------------------------
# chatbot/deep_investigation.py
# ---------------------------------------------------------------------------


class TestHasDeepInvestigationSignal(unittest.TestCase):
    def test_two_weak_signals_returns_true(self) -> None:
        from nexo.deep_investigation import has_deep_investigation_signal

        # "runtime" and "pipeline" are both WEAK_DEEP_INVESTIGATION_MARKERS
        result = has_deep_investigation_signal("runtime pipeline needs review")
        self.assertTrue(result)

    def test_strong_signal_returns_true(self) -> None:
        from nexo.deep_investigation import has_deep_investigation_signal

        result = has_deep_investigation_signal("revisar todo el modulo")
        self.assertTrue(result)

    def test_no_signal_returns_false(self) -> None:
        from nexo.deep_investigation import has_deep_investigation_signal

        result = has_deep_investigation_signal("hola como estas")
        self.assertFalse(result)


class TestRunAdversarialReview(unittest.TestCase):
    def _make_ledger(self, **overrides):
        from nexo.deep_investigation import EvidenceLedger

        defaults = {"objective": "test"}
        defaults.update(overrides)
        return EvidenceLedger(**defaults)

    def test_retrieval_paths_not_cited_adds_guidance(self) -> None:
        from nexo.deep_investigation import run_adversarial_review
        from nexo.validator import ValidationResult

        ledger = self._make_ledger()
        result = run_adversarial_review(
            route_reason="review",
            response="some response without paths",
            validation=ValidationResult(status="PASS"),
            retrieval_paths=("path/to/file.py",),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=False,
        )
        self.assertTrue(any("ruta concreta" in g for g in result.guidance))


# ---------------------------------------------------------------------------
# chatbot/actions.py
# ---------------------------------------------------------------------------


class TestPendingPatchFromAction(unittest.TestCase):
    def _make_action(self, **args_overrides):
        from nexo.contracts import AgentAction

        action = AgentAction(name="propose_patch", args=args_overrides)
        return action

    def _make_context(self, patcher=None):
        from nexo.actions import AgentExecutionContext

        ctx = AgentExecutionContext(
            project_context=MagicMock(),
            patcher=patcher,
        )
        return ctx

    def test_pending_patch_from_dict_arg(self) -> None:
        from nexo.actions import _pending_patch_from_action

        patch_dict = {
            "changes": [{"path": "file.py", "search": "old", "replace": "new", "mode": "replace"}],
            "source_excerpt": "excerpt",
        }
        action = self._make_action(pending_patch=patch_dict)
        ctx = self._make_context()
        result = _pending_patch_from_action(action, ctx)
        self.assertIsNotNone(result)

    def test_pending_patch_from_response_text(self) -> None:
        from nexo.actions import _pending_patch_from_action

        patcher = MagicMock()
        mock_patch = MagicMock()
        patcher.extract.return_value = mock_patch
        action = self._make_action(response_text="some response text with a patch")
        ctx = self._make_context(patcher=patcher)
        result = _pending_patch_from_action(action, ctx)
        self.assertEqual(result, mock_patch)

    def test_pending_patch_empty_changes_returns_none(self) -> None:
        from nexo.actions import _pending_patch_from_action

        action = self._make_action(changes=[{"not_a_valid_key": "x"}])
        ctx = self._make_context()
        result = _pending_patch_from_action(action, ctx)
        self.assertIsNone(result)


class TestActionRegistryExceptionRedaction(unittest.TestCase):
    def test_handler_exception_redacts_error(self) -> None:
        from nexo.actions import ActionRegistry, AgentExecutionContext
        from nexo.contracts import AgentAction

        secret = "sk-abcdefghijklmnop1234567890"

        class ExplodingRegistry(ActionRegistry):
            def _execute_search_code(self, action, context):
                raise RuntimeError(f"token={secret}")

        result = ExplodingRegistry().execute(
            AgentAction(name="search_code"),
            AgentExecutionContext(project_context=MagicMock()),
        )

        self.assertEqual(result.status, "failed")
        self.assertIn("token=[REDACTED]", result.error)
        self.assertNotIn(secret, result.error)


class TestRelatedTests(unittest.TestCase):
    def test_inventory_none_returns_empty(self) -> None:
        from nexo.actions import _related_tests

        result = _related_tests(None, "some/path.py")
        self.assertEqual(result, [])

    def test_inventory_refresh_exception_uses_snapshot(self) -> None:
        from nexo.actions import _related_tests

        inventory = MagicMock()
        inventory.refresh.side_effect = RuntimeError("no refresh")
        inventory.snapshot = MagicMock()
        inventory.snapshot.tests = ["tests/test_foo.py", "tests/test_bar.py"]
        result = _related_tests(inventory, "")
        self.assertIsInstance(result, list)

    def test_no_path_returns_first_tests(self) -> None:
        from nexo.actions import _related_tests

        inventory = MagicMock()
        snapshot = MagicMock()
        snapshot.tests = [f"tests/test_{i}.py" for i in range(10)]
        inventory.refresh.return_value = snapshot
        result = _related_tests(inventory, "")
        self.assertLessEqual(len(result), 8)


if __name__ == "__main__":
    unittest.main()
