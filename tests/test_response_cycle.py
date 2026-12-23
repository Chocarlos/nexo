from __future__ import annotations

import unittest
from types import SimpleNamespace

from nexo.contracts import PendingPlan
from nexo.response_cycle import ResponseCycle, ResponseCycleResult
from nexo.validator import ValidationResult


class ResponseCycleModuleTests(unittest.TestCase):
    def test_response_cycle_result_keeps_pending_plan_and_validation(self) -> None:
        pending = PendingPlan(
            original_input="crea modulo",
            effective_query="crea modulo",
            summary="crear archivo",
            kind="generate_module",
        )
        result = ResponseCycleResult(
            response="Plan propuesto",
            prompt_tokens=0,
            nodes=("router", "pending_plan"),
            validation=ValidationResult(status="PASS"),
            pending_patch=None,
            pipeline_run=None,
            last_task_state=None,
            last_model_alias_used="none",
            model_notice="",
            pending_plan=pending,
        )

        self.assertIs(result.pending_plan, pending)
        self.assertEqual(result.validation.status, "PASS")

    def test_response_cycle_renders_pending_plan(self) -> None:
        pending = PendingPlan(
            original_input="crea modulo",
            effective_query="crea modulo",
            summary="1. Crear modulo\n2. Validar",
            kind="generate_module",
        )

        rendered = ResponseCycle._render_pending_plan(pending)

        self.assertIn("Plan propuesto", rendered)
        self.assertIn("Crear modulo", rendered)

    def test_response_cycle_appends_review_summary(self) -> None:
        rendered = ResponseCycle._append_review_summary(
            "respuesta",
            SimpleNamespace(status="APPROVE", score=48, notes=("ok",)),
        )

        self.assertIn("Revision tecnica automatica", rendered)
        self.assertIn("APPROVE", rendered)

    def test_sanitize_review_response_removes_unsupported_snippet_lines(self) -> None:
        response = "Problema en chatbot/storage.py:5.\nVer tambien chatbot/unknown_module.py para contexto adicional.\n"
        sanitized = ResponseCycle._sanitize_review_response(
            response,
            allowed_paths=("chatbot/storage.py",),
        )
        self.assertIn("chatbot/storage.py", sanitized)
        self.assertNotIn("unknown_module.py", sanitized)

    def test_render_rejected_review_response_contains_score(self) -> None:
        rendered = ResponseCycle._render_rejected_review_response(
            SimpleNamespace(status="REJECT", score=10, notes=("evidencia insuficiente",)),
        )
        self.assertIn("score=10", rendered)
        self.assertIn("evidencia insuficiente", rendered)

    def test_sanitize_review_response_no_allowed_paths_returns_unchanged(self) -> None:
        response = "Revision de chatbot/storage.py:5."
        sanitized = ResponseCycle._sanitize_review_response(response, allowed_paths=())
        self.assertEqual(sanitized, response)

    def test_cloud_rebaseline_requires_policy_opt_in(self) -> None:
        cycle = SimpleNamespace(
            settings=SimpleNamespace(
                model_privacy_mode="local_first",
                allow_cloud_fallback=False,
                ask_before_cloud=False,
            ),
            model_caller=SimpleNamespace(
                model_registry=SimpleNamespace(
                    cloud_fallback=SimpleNamespace(
                        runtime_ready=lambda: True,
                        is_configured=lambda: True,
                    )
                )
            ),
        )

        self.assertFalse(ResponseCycle._cloud_rebaseline_allowed(cycle, "local_default"))

    def test_cloud_rebaseline_allows_ready_cloud_when_policy_permits(self) -> None:
        cycle = SimpleNamespace(
            settings=SimpleNamespace(
                model_privacy_mode="local_first",
                allow_cloud_fallback=True,
                ask_before_cloud=False,
            ),
            model_caller=SimpleNamespace(
                model_registry=SimpleNamespace(
                    cloud_fallback=SimpleNamespace(
                        runtime_ready=lambda: True,
                        is_configured=lambda: True,
                    )
                )
            ),
        )

        self.assertTrue(ResponseCycle._cloud_rebaseline_allowed(cycle, "local_default"))

    def test_cloud_rebaseline_with_ask_before_reaches_model_gate(self) -> None:
        cycle = SimpleNamespace(
            settings=SimpleNamespace(
                model_privacy_mode="local_first",
                allow_cloud_fallback=True,
                ask_before_cloud=True,
            ),
            model_caller=SimpleNamespace(
                model_registry=SimpleNamespace(
                    cloud_fallback=SimpleNamespace(
                        runtime_ready=lambda: True,
                        is_configured=lambda: True,
                    )
                )
            ),
        )

        self.assertTrue(ResponseCycle._cloud_rebaseline_allowed(cycle, "local_default"))


if __name__ == "__main__":
    unittest.main()
