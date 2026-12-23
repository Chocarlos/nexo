from __future__ import annotations

from dataclasses import dataclass

from nexo.code_graph_contracts import ImpactReport, RiskLevel
from nexo.patcher import PendingPatch
from nexo.validator import ResponseValidator, ValidationResult


@dataclass(frozen=True)
class ReviewDecision:
    status: str
    score: int
    validation: ValidationResult
    notes: tuple[str, ...]


class ReviewAgent:
    def __init__(self, *, validator: ResponseValidator) -> None:
        self.validator = validator

    def evaluate(
        self,
        *,
        user_input: str,
        response: str,
        effective_mode: str,
        route_reason: str,
        retrieval_paths: tuple[str, ...],
        pending_patch: PendingPatch | None,
        validation: ValidationResult | None = None,
        impact_report: ImpactReport | None = None,
    ) -> ReviewDecision:
        current_validation = validation or self.validator.validate(
            user_input=user_input,
            response=response,
            effective_mode=effective_mode,
            route_reason=route_reason,
            retrieval_paths=retrieval_paths,
        )
        score = self._score(
            validation=current_validation,
            patch=pending_patch,
            response=response,
            effective_mode=effective_mode,
            route_reason=route_reason,
            impact_report=impact_report,
        )
        validation_status = str(getattr(current_validation, "status", "") or "")
        if validation_status == "FAIL":
            status = "REJECT"
        elif score >= 40:
            status = "APPROVE"
        elif score >= 25:
            status = "REVISE"
        else:
            status = "REJECT"
        impact_notes = self._impact_notes(impact_report)
        notes = tuple(dict.fromkeys([*current_validation.issues, *current_validation.guidance, *impact_notes]))
        return ReviewDecision(
            status=status,
            score=score,
            validation=current_validation,
            notes=notes,
        )

    @staticmethod
    def _impact_notes(impact_report: ImpactReport | None) -> tuple[str, ...]:
        if impact_report is None or impact_report.risk_level == RiskLevel.LOW:
            return ()
        return (
            f"Impacto estructural {impact_report.risk_level.value}: "
            f"{len(impact_report.direct_dependents)} dependiente(s) directo(s), "
            f"{len(impact_report.affected_tests)} test(s) afectado(s).",
        )

    @staticmethod
    def _score(
        *,
        validation: ValidationResult,
        patch: PendingPatch | None,
        response: str,
        effective_mode: str,
        route_reason: str,
        impact_report: ImpactReport | None = None,
    ) -> int:
        base = 50
        validation_status = str(getattr(validation, "status", "") or "")
        if validation_status == "FAIL":
            base -= 30
        if validation.requires_revision and validation_status != "FAIL":
            base -= 10
        base -= len(validation.issues) * 12
        if patch and patch.changes:
            base += 5
        elif route_reason in {"fix_request", "stack_trace_o_error", "code_edit", "generate_module"}:
            base -= 20
        if effective_mode == "revision" and validation.requires_revision:
            base -= 5
        if len(response) > 200:
            base += 3
        # El impacto estructural baja la confianza: un cambio de alto impacto exige
        # mas escrutinio (mas probable REVISE), uno critico aun mas.
        if impact_report is not None:
            if impact_report.risk_level == RiskLevel.CRITICAL:
                base -= 15
            elif impact_report.risk_level == RiskLevel.HIGH:
                base -= 8
        return max(0, min(50, base))
