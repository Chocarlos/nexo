from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from nexo.action_contracts import FILE_MUTATION_ACTIONS
from nexo.validation_profile_runtime import job_profile_missing

OBJECTIVE_STATUSES = {
    "completed",
    "partially_completed",
    "awaiting_approval",
    "blocked",
    "failed",
    "cancelled",
}

# Acciones de SOLO LECTURA: no demuestran cierre de objetivo por si solas
# (NEXO-AUDIT-014). Leer/buscar/inspeccionar contexto no implica trabajo realizado.
_READ_ONLY_ACTIONS = frozenset(
    {
        "read_file",
        "search_repo",
        "retrieve_context",
        "inspect_inventory",
        "list_files",
        "list_dir",
        "grep",
        "gather_context",
    }
)

_MISSION_TEST_TOOLS = frozenset({"run_tests", "verify_patch"})


@dataclass(frozen=True)
class ObjectiveEvaluation:
    status: str
    confidence: float
    evidence: tuple[str, ...] = ()
    missing_requirements: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    next_recommended_action: str | None = None
    should_continue: bool = False
    should_repair: bool = False
    should_request_approval: bool = False
    final_summary_notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in OBJECTIVE_STATUSES:
            raise ValueError(f"Estado de evaluacion invalido: {self.status}")
        object.__setattr__(self, "confidence", max(0.0, min(1.0, float(self.confidence))))

    @property
    def summary(self) -> str:
        if self.final_summary_notes:
            return " ".join(self.final_summary_notes)
        if self.evidence:
            return "Evidencia: " + "; ".join(self.evidence[:3])
        if self.missing_requirements:
            return "Falta: " + "; ".join(self.missing_requirements[:3])
        return self.status

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
            "missing_requirements": list(self.missing_requirements),
            "risks": list(self.risks),
            "next_recommended_action": self.next_recommended_action,
            "should_continue": self.should_continue,
            "should_repair": self.should_repair,
            "should_request_approval": self.should_request_approval,
            "final_summary_notes": list(self.final_summary_notes),
        }


class ObjectiveEvaluator:
    """Deterministic evidence gate for mission/job closure."""

    def evaluate_job(self, job, working_memory=None) -> ObjectiveEvaluation:
        if str(getattr(job, "status", "")) == "cancelled":
            return ObjectiveEvaluation("cancelled", 1.0, evidence=("job cancelado",))

        if self._has_pending_approval(job):
            return ObjectiveEvaluation(
                "awaiting_approval",
                0.95,
                evidence=("existe aprobacion pendiente",),
                missing_requirements=("aprobacion humana",),
                should_request_approval=True,
                next_recommended_action="esperar /approve o cancelacion",
                final_summary_notes=("La mision necesita aprobacion antes de continuar.",),
            )

        if getattr(job, "pending_patch", None):
            return ObjectiveEvaluation(
                "partially_completed",
                0.75,
                evidence=("hay patch pendiente registrado",),
                missing_requirements=("patch aplicado y validado",),
                should_continue=True,
                next_recommended_action="clasificar/aplicar patch o pedir aprobacion",
            )

        repair_status = self._last_repair_status(job)
        if repair_status in {"FAIL", "BLOCKED"}:
            return ObjectiveEvaluation(
                "failed",
                0.9,
                evidence=(f"repair_loop={repair_status}",),
                missing_requirements=("repair exitoso",),
                risks=("el repair no resolvio el objetivo",),
                final_summary_notes=("El repair loop termino sin solucion verificable.",),
            )

        from nexo.test_evidence_history import effective_observations

        observations = effective_observations(working_memory)
        test_failure = self._test_failure(observations)
        if test_failure:
            return ObjectiveEvaluation(
                "failed",
                0.9,
                evidence=(test_failure,),
                missing_requirements=("tests_failed",),
                risks=("validacion semantica fallida",),
                should_repair=True,
                next_recommended_action="repair_patch",
            )

        validation_failure = self._validation_failure(job)
        if validation_failure:
            return ObjectiveEvaluation(
                "failed",
                0.9,
                evidence=(validation_failure,),
                missing_requirements=("validacion post-patch sin fallos criticos",),
                risks=("validation_report critico",),
                should_repair=True,
                next_recommended_action="repair_patch",
            )

        profile_missing = job_profile_missing(job, working_memory)
        if profile_missing:
            return ObjectiveEvaluation(
                "partially_completed",
                0.6,
                missing_requirements=profile_missing,
                should_continue=True,
                next_recommended_action="reunir evidencia del perfil de validacion",
            )
        completion = self._completion_evaluation(job)
        if completion and completion.get("status") in {"COMPLETE", "completed"}:
            evidence = self._evidence_from_completion(completion)
            # NEXO-AUDIT-014: una afirmacion COMPLETE (del LLM, en completion_evaluation)
            # NO cierra por si sola. Exige evidencia objetiva real: tests verdes, patch
            # aplicado, cierre real u observaciones de herramientas con resultado. El texto
            # libre de completion_evaluation no es evidencia suficiente.
            if self._has_objective_evidence(job, observations):
                return ObjectiveEvaluation(
                    "completed",
                    _confidence(completion.get("confidence", 0.8)),
                    evidence=evidence or ("completion_evaluation=COMPLETE",),
                    final_summary_notes=(str(completion.get("summary", "")) or "Objetivo cumplido con evidencia.",),
                )
            return ObjectiveEvaluation(
                "partially_completed",
                0.5,
                evidence=evidence,
                missing_requirements=("evidencia objetiva (tests/patch/checkpoints/observaciones)",),
                should_continue=True,
                next_recommended_action="reunir evidencia verificable antes de cerrar",
            )

        passed_tests = self._passed_tests(observations)
        if _objective_requests_tests(str(getattr(job, "objective", ""))) and not passed_tests:
            return ObjectiveEvaluation(
                "partially_completed",
                0.55,
                evidence=self._generic_evidence(job, observations),
                missing_requirements=("tests_failed",),
                should_continue=True,
                next_recommended_action="run_tests",
            )
        close_evidence = self._close_job_evidence(job, observations)
        if close_evidence:
            return ObjectiveEvaluation(
                "completed",
                0.78,
                evidence=close_evidence,
                final_summary_notes=(str(getattr(job, "final_result", "")) or "Mision cerrada por accion final.",),
            )
        if passed_tests and not getattr(job, "pending_patch", None):
            objective_text = str(getattr(job, "objective", ""))
            if _objective_requests_tests(objective_text) or self._applied_patch(job, observations):
                return ObjectiveEvaluation(
                    "completed",
                    0.82,
                    evidence=passed_tests,
                    final_summary_notes=("Tests ejecutados sin fallos y sin patch pendiente.",),
                )
            # NEXO-AUDIT-015: tests genericos verdes NO cierran un objetivo amplio (sin
            # foco en tests ni patch aplicado). Se exige evidencia especifica de cierre.
            return ObjectiveEvaluation(
                "partially_completed",
                0.55,
                evidence=passed_tests,
                missing_requirements=("cierre verificable del objetivo (no solo tests genericos)",),
                should_continue=True,
                next_recommended_action="evaluar objetivo final o validar especificamente",
            )

        if self._limit_reached(job):
            return ObjectiveEvaluation(
                "blocked",
                0.85,
                evidence=("limite de runtime alcanzado",),
                missing_requirements=("presupuesto adicional o replanificacion",),
                next_recommended_action="resume/replan",
            )

        evidence = self._generic_evidence(job, observations)
        if evidence:
            return ObjectiveEvaluation(
                "partially_completed",
                0.55,
                evidence=evidence,
                missing_requirements=("criterio de cierre verificable",),
                should_continue=True,
                next_recommended_action="evaluar objetivo final o validar",
            )

        return ObjectiveEvaluation(
            "partially_completed",
            0.25,
            missing_requirements=("evidencia estructurada suficiente",),
            should_continue=True,
            next_recommended_action="gather_context",
        )

    def evaluate_mission(self, mission) -> ObjectiveEvaluation:
        if str(getattr(mission, "status", "")) == "cancelled":
            return ObjectiveEvaluation("cancelled", 1.0, evidence=("mision cancelada",))
        approvals = tuple(getattr(mission, "approvals_required", ()) or ())
        if any(str(getattr(item, "status", "pending")) == "pending" for item in approvals):
            return ObjectiveEvaluation(
                "awaiting_approval",
                0.95,
                evidence=("mision tiene aprobacion pendiente",),
                should_request_approval=True,
                missing_requirements=("aprobacion humana",),
            )
        if str(getattr(mission, "blocked_reason", "")):
            return ObjectiveEvaluation(
                "blocked",
                0.8,
                evidence=(str(getattr(mission, "blocked_reason", "")),),
                missing_requirements=("desbloquear razon de bloqueo",),
            )
        if getattr(mission, "rollbacks", ()):
            return ObjectiveEvaluation(
                "failed",
                0.85,
                evidence=("rollback registrado",),
                missing_requirements=("solucion posterior al rollback",),
            )
        tests = tuple(getattr(mission, "tests_run", ()) or ())
        tools = tuple(getattr(mission, "tool_calls", ()) or ())
        final_confidence = _confidence(getattr(mission, "final_confidence", 0.0))
        if bool(getattr(mission, "objective_completed", False)) and final_confidence >= 0.5:
            evidence = self._mission_objective_evidence(mission, tools)
            if evidence:
                return ObjectiveEvaluation("completed", final_confidence, evidence=evidence)
            return ObjectiveEvaluation(
                "partially_completed",
                0.5,
                evidence=self._mission_generic_evidence(mission, tools),
                missing_requirements=("evidencia objetiva de cierre",),
                should_continue=True,
                next_recommended_action="reunir evidencia verificable antes de cerrar",
            )
        passed_tests = self._mission_passed_tests(tools)
        if passed_tests:
            objective_text = str(getattr(mission, "objective", ""))
            if _objective_requests_tests(objective_text) or self._mission_patch_evidence(mission, tools):
                return ObjectiveEvaluation(
                    "completed",
                    0.72,
                    evidence=passed_tests,
                    final_summary_notes=("La mision ejecuto validacion verificable sin bloqueo registrado.",),
                )
            return ObjectiveEvaluation(
                "partially_completed",
                0.55,
                evidence=passed_tests,
                missing_requirements=("cierre verificable del objetivo (no solo tests genericos)",),
                should_continue=True,
                next_recommended_action="evaluar objetivo final o validar especificamente",
            )
        if tests:
            return ObjectiveEvaluation(
                "partially_completed",
                0.45,
                evidence=tuple(f"test: {item}" for item in tests[:3]),
                missing_requirements=("resultado verificable de tests",),
                should_continue=True,
            )
        if tools:
            return ObjectiveEvaluation(
                "partially_completed",
                0.55,
                evidence=self._mission_generic_evidence(mission, tools),
                missing_requirements=("validacion final verificable",),
                should_continue=True,
            )
        return ObjectiveEvaluation(
            "partially_completed",
            0.25,
            missing_requirements=("evidencia estructurada suficiente",),
            should_continue=True,
        )

    @staticmethod
    def _has_pending_approval(job) -> bool:
        if str(getattr(job, "status", "")) == "awaiting_approval":
            return True
        if bool(getattr(job, "requires_approval", False)) and not getattr(job, "approved_at", None):
            return True
        artifacts = getattr(job, "artifacts", {}) if isinstance(getattr(job, "artifacts", {}), dict) else {}
        pending_action = artifacts.get("pending_action")
        return isinstance(pending_action, dict) and bool(pending_action.get("requires_confirmation"))

    @staticmethod
    def _last_repair_status(job) -> str:
        artifacts = getattr(job, "artifacts", {}) if isinstance(getattr(job, "artifacts", {}), dict) else {}
        repair = artifacts.get("last_repair")
        if isinstance(repair, dict):
            return str(repair.get("status", "")).upper()
        return ""

    @staticmethod
    def _test_failure(observations: Iterable[object]) -> str:
        for observation in observations:
            if str(getattr(observation, "action_type", "")) != "run_tests":
                continue
            excerpt = str(getattr(observation, "output_excerpt", "")).lower()
            status = str(getattr(observation, "status", "")).upper()
            if status in {"FAILED", "FAIL"}:
                return "run_tests fallo"
            if "returncode: 0" not in excerpt and 'returncode": 0' not in excerpt:
                return "run_tests returncode != 0"
        return ""

    @staticmethod
    def _passed_tests(observations: Iterable[object]) -> tuple[str, ...]:
        passed: list[str] = []
        for observation in observations:
            if str(getattr(observation, "action_type", "")) != "run_tests":
                continue
            excerpt = str(getattr(observation, "output_excerpt", "")).lower()
            if "returncode: 0" in excerpt or 'returncode": 0' in excerpt:
                passed.append("run_tests returncode=0")
        return tuple(passed)

    @staticmethod
    def _validation_failure(job) -> str:
        artifacts = getattr(job, "artifacts", {}) if isinstance(getattr(job, "artifacts", {}), dict) else {}
        for key in ("post_patch_verification", "validation_report"):
            report = artifacts.get(key)
            if isinstance(report, dict):
                passed = report.get("passed")
                if passed is False:
                    return f"{key}=failed"
                status = str(report.get("status", "")).upper()
                if status in {"FAIL", "FAILED", "BLOCKED"}:
                    return f"{key}={status}"
        return ""

    @staticmethod
    def _completion_evaluation(job) -> dict[str, object] | None:
        artifacts = getattr(job, "artifacts", {}) if isinstance(getattr(job, "artifacts", {}), dict) else {}
        evaluation = artifacts.get("completion_evaluation")
        return evaluation if isinstance(evaluation, dict) else None

    @staticmethod
    def _evidence_from_completion(completion: dict[str, object]) -> tuple[str, ...]:
        evidence = completion.get("evidence")
        if isinstance(evidence, list):
            return tuple(str(item) for item in evidence if str(item).strip())
        summary = str(completion.get("summary", "")).strip()
        return (summary,) if summary else ()

    @staticmethod
    def _close_job_evidence(job, observations: Iterable[object]) -> tuple[str, ...]:
        if str(getattr(job, "final_result", "")).strip():
            return ("final_result registrado",)
        for observation in observations:
            action_type = str(getattr(observation, "action_type", ""))
            if action_type in {"close_job", "close_mission"}:
                return ("close_mission ejecutado",)
            if action_type == "final_report":
                return ("final_report ejecutado",)
        return ()

    @staticmethod
    def _limit_reached(job) -> bool:
        reason = str(getattr(job, "blocked_reason", "")).lower()
        if "max_" in reason or "budget" in reason or "limite" in reason:
            return True
        artifacts = getattr(job, "artifacts", {}) if isinstance(getattr(job, "artifacts", {}), dict) else {}
        return bool(artifacts.get("limit_reached"))

    @staticmethod
    def _generic_evidence(job, observations: Iterable[object]) -> tuple[str, ...]:
        evidence: list[str] = []
        for observation in observations:
            action = str(getattr(observation, "action_type", ""))
            status = str(getattr(observation, "status", ""))
            if action and status:
                evidence.append(f"{action}/{status}")
        if getattr(job, "affected_paths", ()):
            evidence.append("paths: " + ", ".join(tuple(getattr(job, "affected_paths", ()))[:3]))
        return tuple(evidence[:6])

    def _has_objective_evidence(self, job, observations: Iterable[object]) -> bool:
        # NEXO-AUDIT-014: evidencia objetiva REAL (no la afirmacion del LLM): tests
        # verdes, patch aplicado, cierre real u observaciones de herramientas que se
        # ejecutaron con resultado concreto. Una declaracion COMPLETE sin nada de esto
        # no cuenta como evidencia.
        observations = tuple(observations or ())
        if self._passed_tests(observations):
            return True
        if self._applied_patch(job, observations):
            return True
        if self._close_job_evidence(job, observations):
            return True
        # Las acciones de SOLO LECTURA no son evidencia de cierre: leer/buscar contexto
        # no demuestra que un objetivo ("implementar X") este cumplido. Solo cuentan
        # acciones que mutan o verifican (apply_patch, edit, run_*, validate, etc.).
        for observation in observations:
            action = str(getattr(observation, "action_type", ""))
            status = str(getattr(observation, "status", "")).lower()
            if action and action not in _READ_ONLY_ACTIONS and status in {"completed", "pass", "ok"}:
                return True
        return False

    def _mission_objective_evidence(self, mission, tools: Iterable[object]) -> tuple[str, ...]:
        passed_tests = self._mission_passed_tests(tools)
        if passed_tests:
            return passed_tests
        if self._mission_patch_evidence(mission, tools):
            return ("patch aplicado/modificacion registrada",)
        close_evidence = self._mission_close_evidence(tools)
        if close_evidence:
            return close_evidence
        return ()

    @staticmethod
    def _mission_passed_tests(tools: Iterable[object]) -> tuple[str, ...]:
        evidence: list[str] = []
        for item in tools:
            name = str(getattr(item, "name", ""))
            if name not in _MISSION_TEST_TOOLS:
                continue
            status = str(getattr(item, "status", "")).lower()
            artifacts = getattr(item, "artifacts", {}) if isinstance(getattr(item, "artifacts", {}), dict) else {}
            returncode = artifacts.get("returncode")
            output_excerpt = str(artifacts.get("output_excerpt", "")).lower()
            returncode_ok = (
                str(returncode) == "0" or "returncode: 0" in output_excerpt or 'returncode": 0' in output_excerpt
            )
            if status in {"ok", "completed", "pass", "success"} and returncode_ok:
                command = str(artifacts.get("command", "")).strip()
                evidence.append(f"{name}: {command or 'returncode=0'}")
        return tuple(evidence[:3])

    @staticmethod
    def _mission_patch_evidence(mission, tools: Iterable[object]) -> bool:
        if getattr(mission, "files_modified", ()):
            return True
        if getattr(mission, "patches_applied", ()):
            return True
        for item in tools:
            name = str(getattr(item, "name", ""))
            status = str(getattr(item, "status", "")).lower()
            if name in FILE_MUTATION_ACTIONS | {"repair_patch", "restore_patch"} and status in {
                "ok",
                "completed",
                "pass",
                "success",
            }:
                return True
        return False

    @staticmethod
    def _mission_close_evidence(tools: Iterable[object]) -> tuple[str, ...]:
        evidence: list[str] = []
        for item in tools:
            name = str(getattr(item, "name", ""))
            status = str(getattr(item, "status", "")).lower()
            if name in {"close_job", "close_mission", "final_report"} and status in {
                "ok",
                "completed",
                "pass",
                "success",
            }:
                evidence.append(f"{name} ejecutado")
        return tuple(evidence[:3])

    @staticmethod
    def _mission_generic_evidence(mission, tools: Iterable[object]) -> tuple[str, ...]:
        evidence = [
            f"tool: {getattr(item, 'name', '')}/{getattr(item, 'status', '')}"
            for item in tuple(tools)[:4]
            if str(getattr(item, "name", "")).strip()
        ]
        for path in tuple(getattr(mission, "files_read", ()) or ())[:3]:
            evidence.append(f"contexto: {path}")
        return tuple(evidence[:6])

    @staticmethod
    def _applied_patch(job, observations: Iterable[object]) -> bool:
        if getattr(job, "pending_patch", None):
            return False
        trace = getattr(job, "execution_trace", ()) or ()
        if any(isinstance(event, dict) and str(event.get("event_type", "")) == "patch_applied" for event in trace):
            return True
        return any(
            str(getattr(observation, "action_type", "")) in FILE_MUTATION_ACTIONS
            and str(getattr(observation, "status", "")).lower() in {"completed", "pass"}
            for observation in observations
        )


def _confidence(value: object) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, parsed))


def _objective_requests_tests(objective: str) -> bool:
    lowered = objective.lower()
    return any(marker in lowered for marker in ("test", "tests", "prueba", "valid", "pasando"))
