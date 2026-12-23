from __future__ import annotations

import unittest

from nexo.deep_investigation import (
    DEEP_INVESTIGATION_QUERY_SIGNALS,
    AdversarialReviewResult,
    EvidenceLedger,
    architecture_constraints_for_paths,
    build_completion_checklist,
    extract_search_terms,
    has_deep_investigation_signal,
    infer_relevant_symbols,
    initial_hypotheses,
    is_sensitive_runtime_path,
    run_adversarial_review,
    seed_evidence_ledger,
)
from nexo.validator import ValidationResult


def _pass_validation() -> ValidationResult:
    return ValidationResult(status="PASS", issues=())


def _fail_validation() -> ValidationResult:
    return ValidationResult(status="FAIL", issues=("Bad code",))


class TestAdversarialReviewResult(unittest.TestCase):
    def test_default_fields(self) -> None:
        result = AdversarialReviewResult(status="PASS")
        self.assertEqual(result.status, "PASS")
        self.assertEqual(result.issues, ())
        self.assertEqual(result.guidance, ())
        self.assertEqual(result.checklist, ())

    def test_full_construction(self) -> None:
        result = AdversarialReviewResult(
            status="FAIL",
            issues=("issue1", "issue2"),
            guidance=("guide1",),
            checklist=("check1",),
        )
        self.assertEqual(result.status, "FAIL")
        self.assertEqual(len(result.issues), 2)

    def test_frozen(self) -> None:
        result = AdversarialReviewResult(status="PASS")
        with self.assertRaises((AttributeError, TypeError)):
            result.status = "FAIL"  # type: ignore[misc]


class TestEvidenceLedger(unittest.TestCase):
    def test_init_with_objective(self) -> None:
        ledger = EvidenceLedger(objective="Find the bug")
        self.assertEqual(ledger.objective, "Find the bug")
        self.assertEqual(ledger.inspected_files, [])

    def test_add_inspected_file(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_inspected_file("chatbot/core.py")
        self.assertIn("chatbot/core.py", ledger.inspected_files)

    def test_add_inspected_file_normalizes_backslash(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_inspected_file("chatbot\\core.py")
        self.assertIn("chatbot/core.py", ledger.inspected_files)

    def test_add_inspected_file_no_duplicates(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_inspected_file("chatbot/core.py")
        ledger.add_inspected_file("chatbot/core.py")
        self.assertEqual(len(ledger.inspected_files), 1)

    def test_add_inspected_file_respects_limit(self) -> None:
        ledger = EvidenceLedger(objective="test")
        for i in range(40):
            ledger.add_inspected_file(f"file{i}.py")
        self.assertLessEqual(len(ledger.inspected_files), 32)

    def test_add_search_term(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_search_term("pipeline")
        self.assertIn("pipeline", ledger.searched_terms)

    def test_add_search_term_strips_whitespace(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_search_term("  pipeline  ")
        self.assertIn("pipeline", ledger.searched_terms)

    def test_add_search_term_empty_ignored(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_search_term("   ")
        self.assertEqual(ledger.searched_terms, [])

    def test_add_symbol(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_symbol("SessionManager")
        self.assertIn("SessionManager", ledger.relevant_symbols)

    def test_add_symbol_empty_ignored(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_symbol("")
        self.assertEqual(ledger.relevant_symbols, [])

    def test_add_hypothesis(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_hypothesis("The bug lives in pipeline")
        self.assertIn("The bug lives in pipeline", ledger.hypotheses)

    def test_reject_hypothesis(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.reject_hypothesis("It's not in models")
        self.assertIn("It's not in models", ledger.rejected_hypotheses)

    def test_confirm_finding(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.confirm_finding("Bug is in line 42")
        self.assertIn("Bug is in line 42", ledger.confirmed_findings)

    def test_add_risk(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_risk("Breaking change in API")
        self.assertIn("Breaking change in API", ledger.risks)

    def test_add_validation_step(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_validation_step("Run pytest")
        self.assertIn("Run pytest", ledger.validation_steps)

    def test_add_question(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_question("Why does it fail on edge case?")
        self.assertIn("Why does it fail on edge case?", ledger.unresolved_questions)

    def test_add_test_mapping(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_test_mapping("test_core.py tests SessionManager")
        self.assertIn("test_core.py tests SessionManager", ledger.test_mapping)

    def test_add_architecture_constraint(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_architecture_constraint("Must keep runtime compatibility")
        self.assertIn("Must keep runtime compatibility", ledger.architecture_constraints)

    def test_add_repair_attempt(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_repair_attempt("Attempt 1: changed line 42")
        self.assertIn("Attempt 1: changed line 42", ledger.repair_attempts)

    def test_set_confidence_none(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_confidence(None)
        self.assertIsNone(ledger.confidence)

    def test_set_confidence_clamps_above_one(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_confidence(1.5)
        self.assertEqual(ledger.confidence, 1.0)

    def test_set_confidence_clamps_below_zero(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_confidence(-0.5)
        self.assertEqual(ledger.confidence, 0.0)

    def test_set_confidence_normal_value(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_confidence(0.75)
        self.assertAlmostEqual(ledger.confidence, 0.75)

    def test_set_final_checklist(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_final_checklist(("item1", "  item2  ", ""))
        self.assertEqual(ledger.final_checklist, ["item1", "item2"])

    def test_to_dict(self) -> None:
        ledger = EvidenceLedger(objective="test obj")
        ledger.add_inspected_file("core.py")
        d = ledger.to_dict()
        self.assertEqual(d["objective"], "test obj")
        self.assertIsInstance(d["inspected_files"], list)
        self.assertIn("core.py", d["inspected_files"])

    def test_render_context_basic(self) -> None:
        ledger = EvidenceLedger(objective="Find bug")
        ledger.add_inspected_file("core.py")
        ledger.add_search_term("pipeline")
        result = ledger.render_context()
        self.assertIn("Find bug", result)
        self.assertIn("core.py", result)
        self.assertIn("pipeline", result)

    def test_render_context_with_confidence(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_confidence(0.8)
        result = ledger.render_context()
        self.assertIn("0.80", result)

    def test_render_context_with_final_checklist(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.set_final_checklist(("done1", "done2"))
        result = ledger.render_context()
        self.assertIn("done1", result)

    def test_render_context_with_unresolved_questions(self) -> None:
        ledger = EvidenceLedger(objective="test")
        ledger.add_question("Why does this happen?")
        result = ledger.render_context()
        self.assertIn("Why does this happen?", result)

    def test_render_context_truncates_long_lists(self) -> None:
        ledger = EvidenceLedger(objective="test")
        for i in range(10):
            ledger.add_inspected_file(f"file{i}.py", limit=20)
        result = ledger.render_context(max_items=3)
        self.assertIn("+", result)


class TestExtractSearchTerms(unittest.TestCase):
    def test_extracts_tokens_from_query(self) -> None:
        terms = extract_search_terms("Fix the pipeline issue in core.py")
        self.assertIn("pipeline", terms)
        self.assertIn("core.py", terms)

    def test_skips_short_tokens(self) -> None:
        terms = extract_search_terms("a b c do")
        self.assertEqual(terms, [])

    def test_skips_reserved_words(self) -> None:
        terms = extract_search_terms("para este todo esta nexo sobre")
        self.assertEqual(terms, [])

    def test_no_duplicates(self) -> None:
        terms = extract_search_terms("pipeline pipeline pipeline")
        self.assertEqual(terms.count("pipeline"), 1)

    def test_empty_query(self) -> None:
        terms = extract_search_terms("")
        self.assertEqual(terms, [])


class TestInferRelevantSymbols(unittest.TestCase):
    def test_finds_python_file_references(self) -> None:
        symbols = infer_relevant_symbols("Look at chatbot/core.py and agent_runtime.py")
        self.assertTrue(any("core.py" in s for s in symbols))

    def test_finds_known_keywords(self) -> None:
        symbols = infer_relevant_symbols("Check the pipeline and validator")
        self.assertTrue(any(s.lower() in {"pipeline", "validator"} for s in symbols))

    def test_empty_query(self) -> None:
        symbols = infer_relevant_symbols("")
        self.assertEqual(symbols, [])

    def test_no_duplicates(self) -> None:
        symbols = infer_relevant_symbols("pipeline pipeline pipeline")
        self.assertEqual(symbols.count("pipeline"), 1)


class TestInitialHypotheses(unittest.TestCase):
    def test_debug_fix_kind(self) -> None:
        hyps = initial_hypotheses(
            interpretation_kind="debug_fix",
            target_paths=("chatbot/core.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
        )
        self.assertTrue(any("causa raiz" in h.lower() or "core.py" in h for h in hyps))

    def test_code_edit_kind(self) -> None:
        hyps = initial_hypotheses(
            interpretation_kind="code_edit",
            target_paths=("chatbot/models.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
        )
        self.assertTrue(len(hyps) > 0)

    def test_review_kind(self) -> None:
        hyps = initial_hypotheses(
            interpretation_kind="review",
            target_paths=(),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
        )
        self.assertTrue(len(hyps) > 0)

    def test_generate_module_kind(self) -> None:
        hyps = initial_hypotheses(
            interpretation_kind="generate_module",
            target_paths=("chatbot/new_module.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
        )
        self.assertTrue(len(hyps) > 0)

    def test_unknown_kind_returns_default_hypothesis(self) -> None:
        hyps = initial_hypotheses(
            interpretation_kind="unknown_kind",
            target_paths=(),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
        )
        self.assertTrue(len(hyps) >= 1)

    def test_with_risk_paths_adds_risk_hypothesis(self) -> None:
        hyps = initial_hypotheses(
            interpretation_kind="debug_fix",
            target_paths=("chatbot/core.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=("chatbot/risky.py",),
        )
        self.assertTrue(any("riesgo" in h.lower() for h in hyps))


class TestArchitectureConstraintsForPaths(unittest.TestCase):
    def test_sensitive_path_adds_runtime_constraint(self) -> None:
        constraints = architecture_constraints_for_paths(("chatbot/agent_runtime.py",))
        self.assertTrue(any("runtime" in c.lower() for c in constraints))

    def test_model_path_adds_local_first_constraint(self) -> None:
        constraints = architecture_constraints_for_paths(("chatbot/model_caller.py",))
        self.assertTrue(any("local" in c.lower() for c in constraints))

    def test_python_file_adds_import_constraint(self) -> None:
        constraints = architecture_constraints_for_paths(("chatbot/utils.py",))
        self.assertTrue(any("imports" in c.lower() for c in constraints))

    def test_no_paths_returns_empty(self) -> None:
        constraints = architecture_constraints_for_paths(())
        self.assertEqual(constraints, ())


class TestHasDeepInvestigationSignal(unittest.TestCase):
    def test_matches_known_signal(self) -> None:
        for signal in DEEP_INVESTIGATION_QUERY_SIGNALS:
            with self.subTest(signal=signal):
                query = (
                    f"Please inspect {signal} sin romper nada"
                    if signal
                    in {
                        "runtime",
                        "pipeline",
                        "router",
                        "validator",
                        "agent_runtime",
                        "response_cycle",
                        "patcher",
                        "memoria",
                        "memory",
                        "rag",
                        "seguridad",
                        "autonomia",
                        "autonomía",
                        "autonomÃ­a",
                    }
                    else f"Please {signal} the code"
                )
                self.assertTrue(has_deep_investigation_signal(query))

    def test_no_signal_returns_false(self) -> None:
        self.assertFalse(has_deep_investigation_signal("This is a simple greeting"))

    def test_case_insensitive(self) -> None:
        self.assertTrue(has_deep_investigation_signal("REFACTOR the module"))

    def test_single_weak_marker_without_complexity_is_false(self) -> None:
        self.assertFalse(has_deep_investigation_signal("donde esta el modulo router"))

    def test_single_weak_marker_with_complexity_cue_is_true(self) -> None:
        self.assertTrue(has_deep_investigation_signal("revisa runtime sin romper nada"))


class TestIsSensitiveRuntimePath(unittest.TestCase):
    def test_agent_runtime_is_sensitive(self) -> None:
        self.assertTrue(is_sensitive_runtime_path("chatbot/agent_runtime.py"))

    def test_pipeline_is_sensitive(self) -> None:
        self.assertTrue(is_sensitive_runtime_path("chatbot/pipeline.py"))

    def test_regular_file_is_not_sensitive(self) -> None:
        self.assertFalse(is_sensitive_runtime_path("chatbot/config.py"))

    def test_backslash_path_normalized(self) -> None:
        self.assertTrue(is_sensitive_runtime_path("chatbot\\agent_runtime.py"))

    def test_marker_in_path_segment(self) -> None:
        self.assertTrue(is_sensitive_runtime_path("chatbot/memory/store.py"))


class TestBuildCompletionChecklist(unittest.TestCase):
    def test_basic_checklist_with_no_adversarial(self) -> None:
        ledger = EvidenceLedger(objective="test")
        checklist = build_completion_checklist(
            ledger=ledger,
            validation=_pass_validation(),
            adversarial=None,
            requires_hypothesis_pass=False,
            requires_test_mapping=False,
            pending_patch_paths=(),
        )
        self.assertTrue(any("Problema mapeado" in item for item in checklist))
        self.assertTrue(any("PENDIENTE" in item for item in checklist))

    def test_with_adversarial_result_shows_status(self) -> None:
        ledger = EvidenceLedger(objective="test")
        adversarial = AdversarialReviewResult(status="PASS")
        checklist = build_completion_checklist(
            ledger=ledger,
            validation=_pass_validation(),
            adversarial=adversarial,
            requires_hypothesis_pass=True,
            requires_test_mapping=True,
            pending_patch_paths=(),
        )
        self.assertTrue(any("Revision adversarial: PASS" in item for item in checklist))

    def test_with_pending_patch_paths(self) -> None:
        ledger = EvidenceLedger(objective="test")
        checklist = build_completion_checklist(
            ledger=ledger,
            validation=_pass_validation(),
            adversarial=None,
            requires_hypothesis_pass=False,
            requires_test_mapping=False,
            pending_patch_paths=("chatbot/core.py",),
        )
        self.assertTrue(any("patch" in item.lower() for item in checklist))

    def test_hypothesis_not_required_shows_no_aplica(self) -> None:
        ledger = EvidenceLedger(objective="test")
        checklist = build_completion_checklist(
            ledger=ledger,
            validation=_pass_validation(),
            adversarial=None,
            requires_hypothesis_pass=False,
            requires_test_mapping=False,
            pending_patch_paths=(),
        )
        self.assertTrue(any("NO APLICA" in item for item in checklist))

    def test_hypothesis_required_shows_pendiente(self) -> None:
        ledger = EvidenceLedger(objective="test")
        checklist = build_completion_checklist(
            ledger=ledger,
            validation=_pass_validation(),
            adversarial=None,
            requires_hypothesis_pass=True,
            requires_test_mapping=True,
            pending_patch_paths=(),
        )
        self.assertTrue(any("Hipotesis" in item and "PENDIENTE" in item for item in checklist))


class TestRunAdversarialReview(unittest.TestCase):
    def _make_ledger(self, **overrides) -> EvidenceLedger:
        ledger = EvidenceLedger(objective="investigate something")
        if "files" in overrides:
            for f in overrides["files"]:
                ledger.add_inspected_file(f)
        if "hypotheses" in overrides:
            for h in overrides["hypotheses"]:
                ledger.add_hypothesis(h)
        if "test_mapping" in overrides:
            for t in overrides["test_mapping"]:
                ledger.add_test_mapping(t)
        if "architecture_constraints" in overrides:
            for c in overrides["architecture_constraints"]:
                ledger.add_architecture_constraint(c)
        if "questions" in overrides:
            for q in overrides["questions"]:
                ledger.add_question(q)
        return ledger

    def test_pass_when_all_complete(self) -> None:
        ledger = self._make_ledger(
            files=["core.py"],
            hypotheses=["Bug is in line 42"],
        )
        result = run_adversarial_review(
            route_reason="review",
            response="La causa raiz es evidente",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=True,
        )
        self.assertEqual(result.status, "PASS")

    def test_fail_when_no_files_and_no_hypotheses(self) -> None:
        ledger = EvidenceLedger(objective="test")
        result = run_adversarial_review(
            route_reason="code_edit",
            response="response here",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=True,
        )
        self.assertIn(result.status, {"FAIL", "REVISE"})

    def test_fail_when_validation_already_failed(self) -> None:
        ledger = self._make_ledger(files=["core.py"], hypotheses=["hyp"])
        result = run_adversarial_review(
            route_reason="review",
            response="something",
            validation=_fail_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=True,
        )
        self.assertEqual(result.status, "FAIL")

    def test_unresolved_questions_with_pass_validation_adds_issue(self) -> None:
        ledger = self._make_ledger(files=["core.py"], hypotheses=["hyp"], questions=["Why?"])
        result = run_adversarial_review(
            route_reason="review",
            response="causa raiz encontrada",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=True,
        )
        self.assertTrue(any("preguntas" in issue.lower() for issue in result.issues))

    def test_sensitive_patch_path_without_constraints_adds_issue(self) -> None:
        ledger = self._make_ledger(files=["core.py"], hypotheses=["hyp"])
        result = run_adversarial_review(
            route_reason="fix_request",
            response="causa raiz explicada",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=("chatbot/agent_runtime.py",),
            cloud_fallback_configured=True,
        )
        self.assertTrue(len(result.issues) > 0 or len(result.guidance) > 0)

    def test_no_cloud_fallback_adds_guidance(self) -> None:
        ledger = self._make_ledger(files=["core.py"], hypotheses=["hyp"])
        result = run_adversarial_review(
            route_reason="fix_request",
            response="causa raiz explicada",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=("chatbot/agent_runtime.py",),
            cloud_fallback_configured=False,
        )
        self.assertTrue(any("offline" in g.lower() or "cloud" in g.lower() for g in result.guidance))

    def test_checklist_always_included(self) -> None:
        ledger = EvidenceLedger(objective="test")
        result = run_adversarial_review(
            route_reason="review",
            response="",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=True,
        )
        self.assertTrue(len(result.checklist) > 0)

    def test_missing_test_mapping_for_code_edit_adds_issue(self) -> None:
        ledger = self._make_ledger(files=["core.py"], hypotheses=["hyp"])
        result = run_adversarial_review(
            route_reason="fix_request",
            response="causa raiz explicada",
            validation=_pass_validation(),
            retrieval_paths=(),
            ledger=ledger,
            pending_patch_paths=(),
            cloud_fallback_configured=True,
        )
        self.assertTrue(any("test" in issue.lower() for issue in result.issues))


class TestSeedEvidenceLedger(unittest.TestCase):
    def test_seeds_from_query(self) -> None:
        ledger = seed_evidence_ledger(
            objective="Investigate the pipeline bug",
            query="Fix the pipeline issue in chatbot/core.py",
            interpretation_kind="debug_fix",
            target_paths=("chatbot/core.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
            max_evidence_items=10,
        )
        self.assertEqual(ledger.objective, "Investigate the pipeline bug")
        self.assertTrue(len(ledger.searched_terms) > 0 or len(ledger.relevant_symbols) > 0)

    def test_hypotheses_seeded(self) -> None:
        ledger = seed_evidence_ledger(
            objective="fix bug",
            query="fix the bug in the system",
            interpretation_kind="debug_fix",
            target_paths=("chatbot/core.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
            max_evidence_items=10,
        )
        self.assertTrue(len(ledger.hypotheses) > 0)

    def test_architecture_constraints_seeded_for_sensitive_path(self) -> None:
        ledger = seed_evidence_ledger(
            objective="fix runtime",
            query="fix agent_runtime bug",
            interpretation_kind="debug_fix",
            target_paths=("chatbot/agent_runtime.py",),
            reference_paths=(),
            output_paths=(),
            risk_paths=(),
            max_evidence_items=10,
        )
        self.assertTrue(len(ledger.architecture_constraints) > 0)


if __name__ == "__main__":
    unittest.main()
