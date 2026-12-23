from __future__ import annotations

from dataclasses import dataclass

from nexo.agent_actions import AgentAction, AgentActionParser
from nexo.job_memory import JobWorkingMemory
from nexo.job_model_routing import model_alias_for_job
from nexo.jobs import AgentJob
from nexo.llm_json import call_json_model_with_retries
from nexo.objective_evaluator import ObjectiveEvaluator as EvidenceObjectiveEvaluator
from nexo.redaction import redact_sensitive_text
from nexo.validation_profile_runtime import job_profile_missing

VALID_EVALUATION_STATUSES = {"COMPLETE", "INCOMPLETE", "BLOCKED"}


@dataclass(frozen=True)
class ObjectiveEvaluation:
    status: str
    confidence: float
    summary: str
    missing_items: tuple[str, ...] = ()
    recommended_actions: tuple[AgentAction, ...] = ()
    evidence: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    next_recommended_action: str = ""
    should_continue: bool = False
    should_repair: bool = False
    should_request_approval: bool = False
    final_summary_notes: tuple[str, ...] = ()
    raw_response: str = ""
    estimated_tokens: int = 0
    attempts: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "confidence": self.confidence,
            "summary": self.summary,
            "missing_items": list(self.missing_items),
            "recommended_actions": [action.to_dict() for action in self.recommended_actions],
            "evidence": list(self.evidence),
            "risks": list(self.risks),
            "next_recommended_action": self.next_recommended_action,
            "should_continue": self.should_continue,
            "should_repair": self.should_repair,
            "should_request_approval": self.should_request_approval,
            "final_summary_notes": list(self.final_summary_notes),
            "raw_response": redact_sensitive_text(self.raw_response, 6000),
            "estimated_tokens": self.estimated_tokens,
            "attempts": self.attempts,
        }


class JobObjectiveEvaluator:
    def __init__(
        self,
        model_caller=None,
        action_parser: AgentActionParser | None = None,
        activity_logger=None,
        *,
        model_alias: str = "local_fast",
    ) -> None:
        self.model_caller = model_caller
        self.action_parser = action_parser or AgentActionParser()
        self.activity_logger = activity_logger
        self.model_alias = model_alias

    def evaluate(
        self,
        job: AgentJob,
        working_memory: JobWorkingMemory,
        *,
        max_json_retries: int = 2,
    ) -> ObjectiveEvaluation:
        deterministic = self._deterministic_evaluation(job, working_memory)
        if deterministic is not None:
            return deterministic
        if self.model_caller is None:
            return ObjectiveEvaluation(
                status="INCOMPLETE",
                confidence=0.2,
                summary="No hay evidencia deterministica suficiente y no hay evaluator LLM configurado.",
                missing_items=("objective_evaluator_llm_unavailable",),
            )
        try:
            json_result = call_json_model_with_retries(
                model_caller=self.model_caller,
                messages=self._messages(job, working_memory),
                model_alias=model_alias_for_job(job, self.model_alias),
                task_reason="agent_objective_evaluation",
                max_retries=max_json_retries,
            )
            raw_response = json_result.raw_response
        except Exception as exc:
            return ObjectiveEvaluation(
                status="BLOCKED",
                confidence=0.0,
                summary=f"objective_evaluator_model_error: {exc}",
            )
        if json_result.payload is None:
            return ObjectiveEvaluation(
                status="BLOCKED",
                confidence=0.0,
                summary="objective_evaluator_invalid_json",
                raw_response=raw_response,
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        payload = json_result.payload
        if not isinstance(payload, dict):
            return ObjectiveEvaluation(
                status="BLOCKED",
                confidence=0.0,
                summary="objective_evaluator_payload_not_object",
                raw_response=raw_response,
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        status = str(payload.get("status", "")).strip().upper()
        if status not in VALID_EVALUATION_STATUSES:
            return ObjectiveEvaluation(
                status="BLOCKED",
                confidence=0.0,
                summary="objective_evaluator_invalid_status",
                raw_response=raw_response,
                estimated_tokens=json_result.estimated_tokens,
                attempts=json_result.attempts,
            )
        recommended: tuple[AgentAction, ...] = ()
        raw_actions = payload.get("recommended_actions", [])
        if isinstance(raw_actions, list) and raw_actions:
            try:
                recommended = tuple(self.action_parser._parse_one(item) for item in raw_actions)
            except ValueError as exc:
                return ObjectiveEvaluation(
                    status="BLOCKED",
                    confidence=0.0,
                    summary=f"objective_evaluator_invalid_action: {exc}",
                    raw_response=raw_response,
                    estimated_tokens=json_result.estimated_tokens,
                    attempts=json_result.attempts,
                )
        summary = str(payload.get("summary", ""))
        missing_items = tuple(str(item) for item in payload.get("missing_items", []) or [])
        if status == "COMPLETE" and not EvidenceObjectiveEvaluator()._has_objective_evidence(
            job, tuple(getattr(working_memory, "observations", ()) or ())
        ):
            # NEXO-AUDIT-014: el evaluador LLM no cierra (COMPLETE) sin evidencia objetiva
            # real (tests verdes / patch aplicado / cierre / observaciones mutantes). Una
            # afirmacion del modelo sin respaldo se degrada a INCOMPLETE en vez de cerrar
            # la mision (defensa post-LLM, consistente con el evidence-gate deterministico).
            status = "INCOMPLETE"
            summary = "COMPLETE del LLM rechazado: falta evidencia objetiva de cierre."
            missing_items = missing_items or ("objective_evidence",)
        return ObjectiveEvaluation(
            status=status,
            confidence=_confidence(payload.get("confidence", 0.0)),
            summary=summary,
            missing_items=missing_items,
            recommended_actions=recommended,
            raw_response=raw_response,
            estimated_tokens=json_result.estimated_tokens,
            attempts=json_result.attempts,
        )

    @staticmethod
    def _deterministic_evaluation(
        job: AgentJob,
        working_memory: JobWorkingMemory,
    ) -> ObjectiveEvaluation | None:
        evidence_evaluation = EvidenceObjectiveEvaluator().evaluate_job(job, working_memory)
        if evidence_evaluation.status == "completed":
            return ObjectiveEvaluation(
                status="COMPLETE",
                confidence=evidence_evaluation.confidence,
                summary=evidence_evaluation.summary,
                evidence=evidence_evaluation.evidence,
                risks=evidence_evaluation.risks,
                next_recommended_action=evidence_evaluation.next_recommended_action or "",
                final_summary_notes=evidence_evaluation.final_summary_notes,
            )
        if evidence_evaluation.status == "awaiting_approval":
            return ObjectiveEvaluation(
                status="INCOMPLETE",
                confidence=evidence_evaluation.confidence,
                summary=evidence_evaluation.summary,
                missing_items=evidence_evaluation.missing_requirements,
                evidence=evidence_evaluation.evidence,
                risks=evidence_evaluation.risks,
                next_recommended_action=evidence_evaluation.next_recommended_action or "",
                should_request_approval=True,
                final_summary_notes=evidence_evaluation.final_summary_notes,
            )
        if evidence_evaluation.status == "failed":
            return ObjectiveEvaluation(
                status="INCOMPLETE" if evidence_evaluation.should_repair else "BLOCKED",
                confidence=evidence_evaluation.confidence,
                summary=evidence_evaluation.summary,
                missing_items=evidence_evaluation.missing_requirements,
                evidence=evidence_evaluation.evidence,
                risks=evidence_evaluation.risks,
                next_recommended_action=evidence_evaluation.next_recommended_action or "",
                should_repair=evidence_evaluation.should_repair,
                final_summary_notes=evidence_evaluation.final_summary_notes,
            )
        if evidence_evaluation.status == "blocked":
            return ObjectiveEvaluation(
                status="BLOCKED",
                confidence=evidence_evaluation.confidence,
                summary=evidence_evaluation.summary,
                missing_items=evidence_evaluation.missing_requirements,
                evidence=evidence_evaluation.evidence,
                risks=evidence_evaluation.risks,
                next_recommended_action=evidence_evaluation.next_recommended_action or "",
                should_continue=evidence_evaluation.should_continue,
                final_summary_notes=evidence_evaluation.final_summary_notes,
            )

        profile_missing = job_profile_missing(job, working_memory)
        if profile_missing:
            return ObjectiveEvaluation(
                status="INCOMPLETE",
                confidence=0.6,
                summary="Falta evidencia del perfil de validacion.",
                missing_items=profile_missing,
                should_continue=True,
            )
        from nexo.test_evidence_history import effective_observations

        for observation in effective_observations(working_memory):
            if observation.action_type == "run_tests":
                excerpt = observation.output_excerpt.lower()
                if "returncode: 0" not in excerpt and 'returncode": 0' not in excerpt:
                    return ObjectiveEvaluation(
                        status="INCOMPLETE",
                        confidence=0.9,
                        summary="Los tests ejecutados no pasaron.",
                        missing_items=("tests_failed",),
                    )
        last_repair = job.artifacts.get("last_repair")
        if isinstance(last_repair, dict) and str(last_repair.get("status", "")).upper() in {"FAIL", "BLOCKED"}:
            return ObjectiveEvaluation(
                status="BLOCKED",
                confidence=0.9,
                summary="El repair_loop termino sin completar el objetivo.",
                missing_items=("repair_loop_failed",),
            )
        if job.pending_patch:
            return ObjectiveEvaluation(
                status="INCOMPLETE",
                confidence=0.8,
                summary="Existe un patch pendiente sin aplicar o validar.",
                missing_items=("pending_patch_not_applied",),
            )
        close_observation = next(
            (item for item in reversed(working_memory.observations) if item.action_type == "close_job"),
            None,
        )
        if close_observation is not None and (job.final_result or close_observation.output_excerpt):
            return ObjectiveEvaluation(
                status="COMPLETE",
                confidence=0.75,
                summary=job.final_result or close_observation.summary,
            )
        # NEXO-AUDIT-014/015: no se auto-COMPLETA por tests genericos verdes aqui. El
        # evidence gate (EvidenceObjectiveEvaluator, arriba) ya cierra los casos legitimos
        # (objetivo de test o patch aplicado); si llego aqui con "partially_completed",
        # se devuelve None para que el evaluador LLM juzgue el objetivo en vez de cerrar
        # un objetivo amplio solo porque alguna suite generica paso.
        return None

    @staticmethod
    def _messages(job: AgentJob, working_memory: JobWorkingMemory) -> list[dict[str, str]]:
        system = (
            "Eres el JobObjectiveEvaluator de Nexo. Evalua si el objetivo esta cumplido. "
            "No marques COMPLETE sin evidencia. Devuelve solo JSON fenced."
        )
        user = (
            f"Objetivo: {job.objective}\n"
            f"Input: {job.input_query}\n"
            f"Estado: {job.status}\n"
            f"Final result actual: {job.final_result or 'sin resultado'}\n"
            f"Artifacts: {', '.join(sorted(job.artifacts.keys())) or 'ninguno'}\n\n"
            f"Memoria de trabajo:\n{working_memory.summarize(5000)}\n\n"
            "Formato:\n"
            "```json\n"
            '{"status":"COMPLETE","confidence":0.0,"summary":"...",'
            '"missing_items":[],"recommended_actions":[]}\n'
            "```"
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _confidence(value: object) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, parsed))
