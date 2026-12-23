from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nexo.action_contracts import FILE_MUTATION_ACTIONS
from nexo.job_memory import JobWorkingMemory, memory_from_job
from nexo.jobs import AgentJob
from nexo.lsp.capabilities import language_for_path
from nexo.patch_record import PatchRecord, PatchRecordStore
from nexo.validation_levels import (
    ValidationDecision,
    ValidationLevelSelector,
)

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.code_graph_contracts import ImpactReport


@dataclass(frozen=True)
class MissionValidationVerdict:
    decision: ValidationDecision
    satisfied: bool
    missing: tuple[str, ...]
    evidence: tuple[str, ...]
    patch_ids: tuple[str, ...]
    # Superficie de impacto estructural (vista C) ya sanitizada, o None si el grafo no
    # esta disponible/listo. Es evidencia informativa: NUNCA contribuye a `missing`.
    impact: dict[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "required_level": int(self.decision.level),
            "required_level_label": self.decision.level.label,
            "level_reason": self.decision.reason,
            "satisfied": self.satisfied,
            "missing": list(self.missing),
            "evidence": list(self.evidence),
            "patch_ids": list(self.patch_ids),
            "impact": self.impact,
            "decision": self.decision.to_dict(),
        }

    def timeline_summary(self) -> str:
        head = f"{self.decision.level.label} ({'cumplido' if self.satisfied else 'no cumplido'})"
        if self.missing:
            return f"{head}: falta {', '.join(self.missing)}"
        return f"{head}: {self.decision.reason}"


class MissionValidationGate:
    """Computes and enforces the required validation level at mission close.

    It does NOT decide success by itself — it produces evidence the runtime's
    completion gate uses to refuse a premature 'success'. Pre-existing test
    failures are never counted against the mission.

    Division de responsabilidades con la vista C del grafo (deliberada, no a medias):
      - El GUARD PRE-WRITE vive en ``RepoPatcher._elevate_for_impact`` — el chokepoint
        de ESCRITURA. Ahi un impacto CRITICAL eleva la confirmacion a ``confirm_strict``
        (awaiting_approval) ANTES de tocar el disco. Ese es el unico punto que puede
        frenar un cambio por impacto estructural.
      - Aqui, al CIERRE de mision (post-patch), el ``ImpactReport`` es SOLO evidencia de
        validacion: se adjunta sanitizado y por contrato JAMAS contribuye a ``missing``
        ni vuelve bloqueante al gate. No se duplica la traversal del guard pre-write; es
        una segunda lectura del mismo sustrato, con proposito de auditoria/reporte.
    """

    def __init__(
        self,
        *,
        record_store: PatchRecordStore | None = None,
        selector: ValidationLevelSelector | None = None,
        lsp_manager=None,
        code_graph: CodeKnowledgeGraph | None = None,
    ) -> None:
        self.record_store = record_store
        self.selector = selector or ValidationLevelSelector()
        self.lsp_manager = lsp_manager
        # Graph layer opcional (vista C). None / no listo / truncado -> comportamiento
        # previo intacto: el gate no anade impacto ni bloquea por el. Acelerador y guardia,
        # nunca un bloqueante.
        self.code_graph = code_graph

    def evaluate(
        self,
        job: AgentJob,
        memory: JobWorkingMemory | None = None,
    ) -> MissionValidationVerdict:
        memory = memory or memory_from_job(job)
        affected = tuple(job.affected_paths)
        task_kind = self._task_kind(job)
        risk_level = str(job.artifacts.get("risk_hint", "normal")) if isinstance(job.artifacts, dict) else "normal"
        diff_lines = self._diff_lines(memory)
        failure_history = self._failure_history(job)

        # Agent-profile orchestration can raise the required validation floor.
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        orchestration = artifacts.get("agent_orchestration")
        profile_floor = None
        if isinstance(orchestration, dict):
            floor = orchestration.get("validation_floor")
            if isinstance(floor, int) and 0 <= floor <= 4:
                profile_floor = floor

        decision = self.selector.select(
            task_kind=task_kind,
            risk_level=risk_level,
            modified_paths=affected,
            diff_line_count=diff_lines,
            failure_history=failure_history,
            agent_profile_floor=profile_floor,
        )

        patch_records: tuple[PatchRecord, ...] = ()
        if self.record_store is not None and job.job_id:
            patch_records = self.record_store.list_for_mission(job.job_id)
        patch_ids = tuple(r.patch_id for r in patch_records)

        # A mission only owes structural/policy evidence if it actually applied
        # a patch. A read-only/inspection job that merely touched files in
        # affected_paths must not be blocked for "missing" verification.
        patch_applied = self._patch_applied(job, memory, patch_records)

        missing: list[str] = []
        evidence: list[str] = []

        if decision.require_structural and patch_applied:
            structural_ok = self._structural_ok(job)
            evidence.append(f"structural={'ok' if structural_ok else 'fail'}")
            if not structural_ok:
                missing.append("verificacion estructural")

        if decision.require_policy_check and patch_applied:
            if patch_records:
                rolled = [r for r in patch_records if r.rollback_status == "rolled_back"]
                evidence.append(f"patch_records={len(patch_records)}, rolled_back={len(rolled)}")
                if rolled and not any(r.validation_result == "PASS" for r in patch_records):
                    missing.append("ningun patch verificado tras rollback")
            elif self.record_store is not None:
                missing.append("sin patch record para cambios aplicados")

        if decision.run_focused_tests and patch_applied:
            tests_ok, classified = self._tests_status(job, memory)
            evidence.append(f"tests={'ok' if tests_ok else 'pending/fail'}")
            if classified:
                evidence.append(classified)
            if not tests_ok:
                missing.append("tests relevantes en verde (sin fallos introducidos)")

        if decision.require_semantic_review and patch_applied:
            semantic_ok = self._semantic_ok(job)
            evidence.append(f"semantic_review={'ok' if semantic_ok else 'pending'}")
            if not semantic_ok:
                missing.append("revision semantica / objetivo confirmado")

        if decision.requires_lsp and patch_applied:
            lsp_note = self._lsp_check(affected)
            evidence.append(lsp_note[0])
            if lsp_note[1]:
                missing.append(lsp_note[1])

        # Vista C (no bloqueante): adjunta la superficie de impacto estructural como
        # evidencia sanitizada. Si el grafo no esta listo/truncado/falla -> impact=None
        # y nada cambia. Por contrato, el impacto JAMAS se anade a `missing`.
        impact = self._impact_for(affected, patch_applied)
        if impact is not None:
            evidence.append(
                f"impact={impact['risk_level']}: "
                f"{impact['direct_dependents_count']} dependiente(s), "
                f"{impact['affected_tests_count']} test(s)"
            )

        satisfied = not missing
        return MissionValidationVerdict(
            decision=decision,
            satisfied=satisfied,
            missing=tuple(missing),
            evidence=tuple(evidence),
            patch_ids=patch_ids,
            impact=impact,
        )

    def _impact_for(self, affected: tuple[str, ...], patch_applied: bool) -> dict[str, object] | None:
        """Calcula la superficie de impacto via el code graph, de forma no bloqueante.

        Solo cuando hubo patch aplicado y el grafo esta listo y completo (no truncado):
        un grafo ausente/incompleto/que falla devuelve None y el gate se comporta como
        antes. El grafo nunca rompe la validacion de mision.

        Nota de diseno: esto es evidencia POST-PATCH. El freno PRE-WRITE por impacto
        CRITICAL ya ocurrio (si correspondia) en ``RepoPatcher._elevate_for_impact``.
        Aqui el resultado nunca se traduce en un bloqueo (ver docstring de la clase).
        """
        graph = self.code_graph
        if not patch_applied or not affected or graph is None:
            return None
        try:
            if not graph.is_ready() or getattr(graph, "truncated", False):
                return None
            report = graph.impact_surface(list(affected))
        except Exception:  # noqa: BLE001 - el grafo nunca rompe el gate
            return None
        return self._serialize_impact(report)

    @staticmethod
    def _serialize_impact(report: ImpactReport) -> dict[str, object]:
        """Serializa el ImpactReport a una vista sanitizada y acotada.

        Solo IDs/paths internos del repo (nunca contenido de archivos), con las listas
        topadas para no inflar artefactos. Mantiene los conteos completos para auditoria.
        """
        cap = 20

        def _capped(items: list[str]) -> list[str]:
            return [str(item) for item in items][:cap]

        return {
            "risk_level": getattr(report.risk_level, "value", str(report.risk_level)),
            "changed_paths": _capped(report.changed_paths),
            "direct_dependents": _capped(report.direct_dependents),
            "direct_dependents_count": len(report.direct_dependents),
            "transitive_risk": _capped(report.transitive_risk),
            "transitive_risk_count": len(report.transitive_risk),
            "affected_tests": _capped(report.affected_tests),
            "affected_tests_count": len(report.affected_tests),
            "recommendation": str(report.recommendation)[:300],
            "truncated": bool(report.truncated),
        }

    def _lsp_check(self, affected: tuple[str, ...]) -> tuple[str, str]:
        """Level-4 diagnostics gate with safe multi-language degradation.

        - No LSP manager / no server installed -> degraded evidence note,
          NOT a blocker (contract: level 4 must not fail without LSP).
        - LSP available and reports errors in changed files -> blocker.
        """
        if self.lsp_manager is None:
            return ("lsp=skip (no configurado; fallback textual/tests)", "")

        changed = {path.replace("\\", "/") for path in affected}
        targets: list[str] = []
        seen_groups: set[str] = set()
        for path in affected:
            language = language_for_path(path)
            if not language:
                continue
            # TypeScript diagnostics already inspect the configured TS/JS
            # workspace; invoking tsc once per changed file only repeats work.
            group = "typescript/javascript" if language in {"typescript", "javascript"} else path
            if group in seen_groups:
                continue
            seen_groups.add(group)
            targets.append(path)
        if not targets:
            return ("lsp=skip (sin archivos con diagnostico soportado; fallback textual/tests)", "")

        available = 0
        unavailable = 0
        diagnostics: list[object] = []
        try:
            for path in targets:
                result = self.lsp_manager.get_diagnostics(path)
                if result.available:
                    available += 1
                    diagnostics.extend(result.payload)
                else:
                    unavailable += 1
        except Exception as exc:  # never let LSP break the gate
            return (f"lsp=error degradado ({exc})", "")
        if available == 0:
            return ("lsp=unavailable, fallback checks executed", "")

        errors = [
            d
            for d in diagnostics
            if getattr(d, "severity", "") == "error" and getattr(d, "path", "").replace("\\", "/") in changed
        ]
        if errors:
            return (
                f"lsp=fail ({len(errors)} error(es) en archivos modificados)",
                "diagnosticos LSP con errores en archivos modificados",
            )
        degraded = f"; {unavailable} ruta(s) con fallback" if unavailable else ""
        return (f"lsp=ok (sin errores en archivos modificados{degraded})", "")

    @staticmethod
    def _task_kind(job: AgentJob) -> str:
        objective = job.objective.lower()
        kind = str(job.kind or "").lower()
        if any(m in objective for m in ("refactor", "migra", "reescribe")):
            return "refactor"
        if any(m in objective for m in ("corrige", "arregla", "fix", "bug", "falla", "error")):
            return "bugfix"
        if kind in {"patch", "code_edit"} or any(m in objective for m in ("crea", "implementa", "modifica")):
            return "patch"
        if kind in {"analysis", "review"} or any(m in objective for m in ("explica", "analiza", "revisa")):
            return "analisis"
        return "general"

    @staticmethod
    def _diff_lines(memory: JobWorkingMemory) -> int:
        total = 0
        for obs in memory.observations:
            if obs.action_type in {"apply_patch", "propose_patch"}:
                total += obs.output_excerpt.count("\n")
        return total

    @staticmethod
    def _failure_history(job: AgentJob) -> tuple[str, ...]:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        history = artifacts.get("module_failure_history")
        if isinstance(history, list):
            return tuple(str(item) for item in history)
        return ()

    @staticmethod
    def _patch_applied(job: AgentJob, memory: JobWorkingMemory, patch_records) -> bool:
        if patch_records:
            return True
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        if isinstance(artifacts.get("post_patch_verification"), dict):
            return True
        if isinstance(artifacts.get("test_failure_classification"), dict):
            return True
        for obs in memory.observations:
            if obs.action_type in FILE_MUTATION_ACTIONS and obs.status in {"completed", "PASS"}:
                return True
        return False

    @staticmethod
    def _structural_ok(job: AgentJob) -> bool:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        report = artifacts.get("post_patch_verification")
        if isinstance(report, dict):
            return report.get("passed") is not False and str(report.get("structural", "PASS")).upper() in {"PASS", ""}
        # No patch applied -> structural check vacuously satisfied.
        return not job.affected_paths

    @staticmethod
    def _semantic_ok(job: AgentJob) -> bool:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        completion = artifacts.get("completion_evaluation")
        if isinstance(completion, dict):
            return str(completion.get("status", "")).upper() == "COMPLETE"
        return False

    @staticmethod
    def _tests_status(job: AgentJob, memory: JobWorkingMemory) -> tuple[bool, str]:
        from nexo.test_evidence_history import current_tests_passed, history_for_memory

        history = history_for_memory(memory)
        if history.runs or history.incomplete:
            return current_tests_passed(memory), "evidencia vigente por comando/directorio/revision"
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        classification = artifacts.get("test_failure_classification")
        if isinstance(classification, dict):
            introduced = classification.get("introduced") or []
            summary = str(classification.get("summary", ""))
            return (not introduced, f"classification: {summary}")
        return (False, "")
