from __future__ import annotations

import unittest
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# chatbot/intent_classifier.py gaps
# ---------------------------------------------------------------------------


class TestIntentClassificationEffectiveMode(unittest.TestCase):
    def test_effective_mode_returns_mode_hint(self) -> None:
        from nexo.intent_classifier import IntentClassification, IntentKind

        ic = IntentClassification(
            kind=IntentKind.SIMPLE_ANSWER,
            confidence=0.8,
            reason="test",
            mode_hint="depuracion",
        )
        self.assertEqual(ic.effective_mode, "depuracion")

    def test_effective_mode_empty_string(self) -> None:
        from nexo.intent_classifier import IntentClassification, IntentKind

        ic = IntentClassification(kind=IntentKind.SIMPLE_ANSWER, confidence=0.5)
        self.assertEqual(ic.effective_mode, "")


class TestIntentClassifierClassify(unittest.TestCase):
    def setUp(self) -> None:
        from nexo.intent_classifier import IntentClassifier

        self.classifier = IntentClassifier()

    def test_empty_input_returns_simple_answer(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("")
        self.assertEqual(result.kind, IntentKind.SIMPLE_ANSWER)

    def test_control_command_returns_control_request(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("/status")
        self.assertEqual(result.kind, IntentKind.CONTROL_REQUEST)

    def test_legacy_command_returns_simple_answer(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("/some_legacy_command")
        self.assertEqual(result.kind, IntentKind.SIMPLE_ANSWER)

    def test_approval_marker_returns_approval_response(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("apruebo")
        self.assertEqual(result.kind, IntentKind.APPROVAL_RESPONSE)

    def test_cancel_marker_returns_approval_response(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("cancela")
        self.assertEqual(result.kind, IntentKind.APPROVAL_RESPONSE)

    def test_explanation_request_returns_simple_answer(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("explica cómo funciona")
        self.assertEqual(result.kind, IntentKind.SIMPLE_ANSWER)

    def test_autonomous_mission_classification(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("corrige el bug en el módulo de tests")
        self.assertEqual(result.kind, IntentKind.AUTONOMOUS_MISSION)

    def test_analysis_request_returns_assisted_analysis(self) -> None:
        from nexo.intent_classifier import IntentKind

        result = self.classifier.classify("revisa los riesgos en este archivo")
        self.assertEqual(result.kind, IntentKind.ASSISTED_ANALYSIS)

    def test_mode_hint_depuracion(self) -> None:
        from nexo.intent_classifier import IntentClassifier

        mode = IntentClassifier._mode_hint("arregla el bug en el traceback")
        self.assertEqual(mode, "depuracion")

    def test_mode_hint_programacion(self) -> None:
        from nexo.intent_classifier import IntentClassifier

        mode = IntentClassifier._mode_hint("crea un nuevo modulo")
        self.assertEqual(mode, "programacion")

    def test_mode_hint_revision(self) -> None:
        from nexo.intent_classifier import IntentClassifier

        mode = IntentClassifier._mode_hint("revisa los riesgos")
        self.assertEqual(mode, "revision")

    def test_mode_hint_explicacion(self) -> None:
        from nexo.intent_classifier import IntentClassifier

        mode = IntentClassifier._mode_hint("explica que hace")
        self.assertEqual(mode, "explicacion")

    def test_mode_hint_empty_default(self) -> None:
        from nexo.intent_classifier import IntentClassifier

        mode = IntentClassifier._mode_hint("something neutral")
        self.assertEqual(mode, "")


# ---------------------------------------------------------------------------
# chatbot/pipeline_types.py gaps
# ---------------------------------------------------------------------------


class TestPipelineRunReasoningPhaseSummary(unittest.TestCase):
    def _make_run(self, **kwargs):
        from nexo.contracts import TaskRuntimeState
        from nexo.pipeline_types import (
            PipelineInterpretation,
            PipelinePlan,
            PipelineRun,
        )

        interp = PipelineInterpretation(
            raw_query="test query",
            effective_query="effective test query",
            kind="dev",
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
        defaults = {
            "interpretation": interp,
            "plan": plan,
            "gathered_files": (),
            "gathered_context": "",
            "execution_notes": (),
            "task_state": TaskRuntimeState(status="idle", current_step="", loop_iteration=0),
            "files_per_depth": (),
        }
        defaults.update(kwargs)
        return PipelineRun(**defaults)

    def test_basic_summary_rendered(self) -> None:
        run = self._make_run()
        summary = run.reasoning_phase_summary()
        self.assertIsInstance(summary, str)
        self.assertIn("Interpretacion", summary)

    def test_long_execution_notes_truncated_with_omission(self) -> None:
        # More than 6 execution_notes triggers the omission note
        notes = tuple(f"nota {i}" for i in range(8))
        run = self._make_run(execution_notes=notes)
        summary = run.reasoning_phase_summary()
        self.assertIn("omitida", summary)

    def test_files_per_depth_included(self) -> None:
        run = self._make_run(files_per_depth=(("file1.py", "file2.py"),))
        summary = run.reasoning_phase_summary()
        self.assertIn("nivel 0", summary)

    def test_very_long_summary_truncated(self) -> None:
        long_strategy = "s" * 2500
        run = self._make_run(strategy_summary=long_strategy)
        summary = run.reasoning_phase_summary()
        self.assertIn("truncado", summary)

    def test_evidence_ledger_rendered(self) -> None:
        mock_ledger = MagicMock()
        mock_ledger.render_context.return_value = "ledger content"
        run = self._make_run(evidence_ledger=mock_ledger)
        summary = run.reasoning_phase_summary()
        self.assertIn("Ledger", summary)
        mock_ledger.render_context.assert_called_once()

    def test_no_evidence_ledger_shows_no_aplica(self) -> None:
        run = self._make_run(evidence_ledger=None)
        summary = run.reasoning_phase_summary()
        self.assertIn("no aplica", summary)


# ---------------------------------------------------------------------------
# chatbot/session.py gaps
# ---------------------------------------------------------------------------


class TestSafeAgentGoalFromDict(unittest.TestCase):
    def _import_helper(self):
        from nexo.session import _safe_agent_goal_from_dict

        return _safe_agent_goal_from_dict

    def test_none_returns_none(self) -> None:
        _safe = self._import_helper()
        result = _safe(None)
        self.assertIsNone(result)

    def test_invalid_payload_returns_none(self) -> None:
        _safe = self._import_helper()
        result = _safe({"totally_invalid": "data_that_wont_parse"})
        self.assertIsNone(result)

    def test_type_error_returns_none(self) -> None:
        _safe = self._import_helper()
        # success_criteria=42 causes TypeError when iterating over an integer inside from_dict
        result = _safe({"raw_user_input": "goal", "success_criteria": 42})
        self.assertIsNone(result)


class TestSafeAgentStateFromDict(unittest.TestCase):
    def test_invalid_returns_none(self) -> None:
        from nexo.session import _safe_agent_state_from_dict

        result = _safe_agent_state_from_dict(None)
        self.assertIsNone(result)


class TestSafeAgentActionsFromList(unittest.TestCase):
    def test_empty_list_returns_empty_tuple(self) -> None:
        from nexo.session import _safe_agent_actions_from_list

        result = _safe_agent_actions_from_list([])
        self.assertEqual(result, ())

    def test_invalid_items_skipped(self) -> None:
        from nexo.session import _safe_agent_actions_from_list

        result = _safe_agent_actions_from_list([{"bad": "data"}, None])
        self.assertEqual(result, ())


class TestSafeActionResultsFromList(unittest.TestCase):
    def test_empty_list_returns_empty_tuple(self) -> None:
        from nexo.session import _safe_action_results_from_list

        result = _safe_action_results_from_list([])
        self.assertEqual(result, ())

    def test_invalid_items_skipped(self) -> None:
        from nexo.session import _safe_action_results_from_list

        # Non-dict items get converted to None before from_dict, so they're skipped
        result = _safe_action_results_from_list([None, "not_a_dict"])  # type: ignore
        self.assertEqual(result, ())


if __name__ == "__main__":
    unittest.main()
