from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from nexo.job_memory import memory_from_job, modified_paths_from_memory
from nexo.mission_todo import render_todos, todos_from_artifacts
from nexo.mission_verification import MissionVerificationReport, MissionVerifier, SuccessCriterion
from nexo.redaction import SENSITIVE_PAYLOAD_KEYS, redact_payload_tree, redact_sensitive_text
from nexo.storage import JsonlStore, atomic_write_json, atomic_write_text

if TYPE_CHECKING:
    from nexo.license_usage import LicenseUsageStore
    from nexo.licensing import LicenseGate


@dataclass(frozen=True)
class MissionReport:
    """Structured final report for an agentic mission."""

    objective: str
    final_status: Literal["COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "CANCELLED"]
    summary: str
    actions_executed: tuple[str, ...]
    files_inspected: tuple[str, ...]
    files_modified: tuple[str, ...]
    tests_run: tuple[str, ...]
    success_criteria: tuple[SuccessCriterion, ...]
    evidence: tuple[str, ...]
    risks_remaining: tuple[str, ...]
    rollback_performed: bool
    next_recommendation: str
    job_id: str = ""
    confidence: float = 0.0
    generated_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "objective": self.objective,
            "final_status": self.final_status,
            "summary": self.summary,
            "actions_executed": list(self.actions_executed),
            "files_inspected": list(self.files_inspected),
            "files_modified": list(self.files_modified),
            "tests_run": list(self.tests_run),
            "success_criteria": [c.to_dict() for c in self.success_criteria],
            "evidence": list(self.evidence),
            "risks_remaining": list(self.risks_remaining),
            "rollback_performed": self.rollback_performed,
            "next_recommendation": self.next_recommendation,
            "confidence": self.confidence,
            "generated_at": self.generated_at,
        }

    @property
    def is_completed(self) -> bool:
        return self.final_status == "COMPLETED"

    @property
    def is_honest(self) -> bool:
        # A report is honest if COMPLETED only when all required criteria pass
        if self.final_status != "COMPLETED":
            return True
        return all(c.passed for c in self.success_criteria if c.required)


class ReportGenerator:
    def __init__(
        self,
        *,
        data_dir: Path,
        workflow_store: JsonlStore | None,
        license_gate: LicenseGate | None = None,
        usage_store: LicenseUsageStore | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.workflow_store = workflow_store
        self.reports_dir = data_dir / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self._license_gate = license_gate
        self._usage_store = usage_store

    def _license_controls(self) -> tuple[LicenseGate, LicenseUsageStore]:
        # Import perezoso: los reports basicos de mision (generate_mission_report)
        # no pagan gate ni contador por contrato comercial.
        from nexo.license_usage import default_license_usage_store
        from nexo.licensing import LicenseGate

        if self._license_gate is None:
            self._license_gate = LicenseGate()
        if self._usage_store is None:
            self._usage_store = default_license_usage_store()
        return self._license_gate, self._usage_store

    def generate(self, kind: str, focus: str = "") -> Path:
        license_gate, usage_store = self._license_controls()
        # C2b (TOCTOU): la decision de limite y el incremento son UNA seccion
        # critica del store (try_reserve_report_export). El patron anterior
        # (check_limit con lectura del contador + record al final) dejaba la
        # lectura obsoleta bajo concurrencia y permitia N exports con limite 1.
        # Se reserva ANTES de generar: preferimos que un fallo raro posterior a
        # la reserva consuma un slot (se autocorrige en el rollover mensual) a
        # poder exceder el limite comercial; un decremento compensatorio no es
        # robusto ante crash y complica el modelo monotono del contador.
        # En advisory (limit None) el contador avanza igual: visibilidad de uso real.
        export_limit = license_gate.limit_value("max_report_exports")
        allowed, _count = usage_store.try_reserve_report_export(export_limit)
        if not allowed:
            # Mismo texto observable que producia LicenseGate.check_limit.
            edition = str(license_gate.status_payload().get("effective_edition") or "free")
            raise ValueError(f"limite de licencia alcanzado: max_report_exports={export_limit} (edicion={edition})")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", redact_sensitive_text(kind, 80)).strip("-_.") or "report"
        target = self.reports_dir / f"{safe_slug}_{timestamp}.md"
        rows = self.workflow_store.read_all()[-80:] if self.workflow_store else []
        changed_paths: list[str] = []
        for row in rows:
            for path in row.get("pipeline_output_paths", []) or []:
                text = redact_sensitive_text(str(path).strip(), 500)
                if text and text not in changed_paths:
                    changed_paths.append(text)
        repair_rows = [row for row in rows if row.get("repair_loop_status")]
        validations = [str(row.get("validation_status", "")).upper() for row in rows]
        facts = [
            f"- Registros analizados: {len(rows)}",
            f"- Repairs detectados: {len(repair_rows)}",
            f"- Validaciones REVISE: {sum(item == 'REVISE' for item in validations)}",
            f"- Archivos afectados: {', '.join(changed_paths[:12]) or 'sin datos'}",
        ]
        if focus:
            facts.append(f"- Foco solicitado: {redact_sensitive_text(focus, 800)}")
        body = [
            f"# {kind.replace('-', ' ').title()}",
            "",
            f"Fecha: {datetime.now().isoformat(timespec='seconds')}",
            "",
            "## Hechos verificados",
            *facts,
            "",
            "## Inferencias",
            "- El reporte se basa solo en workflow_trace.jsonl y artefactos locales disponibles.",
            "",
            "## Riesgos",
            "- Revisar manualmente cualquier cambio con validaciones REVISE o repair fallido.",
            "",
            "## Pendientes",
            "- Completar verificacion de integracion si el flujo afecto varios modulos.",
            "",
            "## Recomendaciones",
            "- Ejecutar benchmarks recientes y revisar el system_card antes de cerrar cambios mayores.",
        ]
        if kind == "client-summary":
            body = [
                "# Client Summary",
                "",
                "## Estado final",
                f"- Se analizaron {len(rows)} eventos tecnicos recientes del agente.",
                f"- Se detectaron {len(changed_paths)} archivo(s) tocado(s) por los flujos recientes.",
                "- No se incluyen detalles internos del prompt ni del razonamiento intermedio.",
            ]
        if kind == "changelog":
            body = [
                "# Changelog",
                "",
                "## Cambios confirmados",
                *(f"- {path}" for path in changed_paths or ["- Sin cambios confirmados en workflow reciente."]),
            ]
        atomic_write_text(target, redact_sensitive_text("\n".join(body), 20000))
        return target

    def generate_mission_report(
        self,
        job,
        *,
        verification: MissionVerificationReport | None = None,
    ) -> Path:
        structured = MissionReportBuilder().build(job)
        report = verification or MissionVerifier().build_report(job, memory_from_job(job))
        target_dir = self.reports_dir / job.job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "report.md"
        report_json = target_dir / "report.json"
        safe_diff = target_dir / "safe_diff.patch"
        timeline = target_dir / "timeline.jsonl"
        memory = memory_from_job(job)
        files_modified = list(structured.files_modified)
        tests_run = [item.summary for item in memory.observations if item.action_type == "run_tests"]
        files_read: list[str] = []
        for item in memory.observations:
            if item.action_type in {"read_file", "search_repo", "retrieve_context", "inspect_inventory"}:
                files_read.extend(item.paths)
        approvals: list[str] = []
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        pending_action = artifacts.get("pending_action")
        if isinstance(pending_action, dict):
            approvals.append(str(pending_action.get("description", "accion pendiente")))
        if job.requires_approval:
            approvals.append("job.requires_approval")
        rollbacks = [
            str(event.get("reason", "rollback"))
            for event in job.execution_trace
            if "rollback" in str(event.get("event_type", "")).lower()
        ]
        actions = [
            f"{item.get('action_type', '')}/{item.get('status', '')}"
            for item in artifacts.get("actions", [])
            if isinstance(item, dict)
        ]
        validation = report.to_dict()
        todos = todos_from_artifacts(artifacts)
        conflicts = _conflicts_from_artifacts(artifacts)
        subagent_receipts = _subagent_receipts_for_report(self.data_dir, job, artifacts)
        mode_sequence = artifacts.get("mission_mode_sequence", [])
        mode_text = " -> ".join(str(item) for item in mode_sequence) if isinstance(mode_sequence, list) else ""
        if not mode_text:
            mode_text = str(artifacts.get("mission_mode", ""))
        report_payload = structured.to_dict()
        report_payload.update(
            {
                "mode": mode_text,
                "agent_profiles": artifacts.get("agent_profiles", [])
                if isinstance(artifacts.get("agent_profiles"), list)
                else [],
                "subagent_receipts": subagent_receipts,
                "todos": [todo.to_dict() for todo in todos],
                "decisions": _decisions_from_job(job),
                "conflicts": conflicts,
                "report_files": {
                    "report_md": str(target),
                    "report_json": str(report_json),
                    "safe_diff_patch": str(safe_diff),
                    "timeline_jsonl": str(timeline),
                },
            }
        )
        body = [
            "# Nexo Mission Report",
            "",
            "## Objetivo",
            redact_sensitive_text(job.objective, 1200),
            "",
            "## Resumen ejecutivo",
            redact_sensitive_text(structured.summary or job.final_result or report.recommended_next_action, 1200),
            "",
            "## Modo de mision",
            mode_text or "sin modo registrado",
            "",
            "## Agent profiles",
            *(_agent_profile_lines(artifacts) or ["- Sin perfiles registrados."]),
            "",
            "## Subagentes y recibos de delegacion",
            *(_subagent_receipt_lines(subagent_receipts) or ["- Sin delegaciones de subagentes registradas."]),
            "",
            "## Criterios de exito",
            *(
                _bullets(
                    [
                        item.description + (" [PASS]" if item.passed else " [PENDING]")
                        for item in structured.success_criteria
                    ]
                )
                or ["- Sin criterios estructurados."]
            ),
            "",
            "## Progreso",
            *(render_todos(todos) or ["- Sin MissionTodo persistido."]),
            "",
            "## Archivos inspeccionados",
            *(_bullets(list(dict.fromkeys(files_read))) or ["- Sin datos."]),
            "",
            "## Archivos modificados",
            *(_bullets(files_modified) or ["- Sin cambios registrados."]),
            "",
            "## Decisiones tomadas",
            *(_bullets(_decisions_from_job(job)) or ["- Sin decisiones registradas."]),
            "",
            "## Conflictos de workspace",
            *(_conflict_lines(conflicts) or ["- Sin conflictos registrados."]),
            "",
            "## Riesgos detectados",
            *(
                _bullets([*approvals, *rollbacks, *structured.risks_remaining])
                or ["- Sin riesgos pendientes registrados."]
            ),
            "",
            "## Tests ejecutados",
            *(_bullets(tests_run) or ["- No se registraron tests ejecutados."]),
            "",
            "## Diagnostico de fallos de tests",
            *_test_diagnosis_lines(artifacts),
            "",
            "## Resultado de validacion",
            f"- Estado: {report.status}",
            f"- Confianza final: {report.confidence:.2f}",
            f"- Criterios cumplidos: {', '.join(report.passed_criteria) or 'ninguno'}",
            f"- Criterios fallidos: {', '.join(report.failed_criteria) or 'ninguno'}",
            "",
            "## Nivel de validacion exigido",
            *_validation_level_lines(artifacts),
            "",
            "## Registro de patches (auditoria / rollback)",
            *_patch_record_lines(artifacts, job),
            "",
            "## Acciones ejecutadas",
            *(_bullets(actions) or ["- Sin acciones estructuradas registradas."]),
            "",
            "## Patch aplicado",
            _safe_diff_summary(job),
            "",
            "## Estado final",
            structured.final_status,
            "",
            "## Proximos pasos sugeridos",
            structured.next_recommendation or report.recommended_next_action or "Sin proximos pasos registrados.",
            "",
            "## Evidencia",
            *(
                _bullets([redact_sensitive_text(item, 600) for item in report.evidence[:10]])
                or ["- Sin evidencia estructurada."]
            ),
            "",
            "## JSON Resumido",
            "```json",
            redact_sensitive_text(json.dumps(validation, ensure_ascii=False, indent=2), 6000),
            "```",
        ]
        atomic_write_text(target, "\n".join(body))
        atomic_write_json(report_json, _redacted_report_payload(report_payload))
        atomic_write_text(safe_diff, _safe_diff_patch(job))
        _write_timeline(timeline, job.execution_trace)
        return target


class MissionReportBuilder:
    """Builds a MissionReport from a completed/blocked/failed AgentJob."""

    def build(self, job) -> MissionReport:

        memory = memory_from_job(job)
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}

        verification = MissionVerifier().build_report(job, memory)
        final_status = self._map_status(job, verification)
        summary = job.final_result or verification.recommended_next_action or verification.status

        # actions
        raw_actions = artifacts.get("actions")
        if isinstance(raw_actions, list):
            actions_executed = tuple(
                f"{item.get('action_type', '?')}/{item.get('status', '?')}"
                for item in raw_actions
                if isinstance(item, dict)
            )
        else:
            actions_executed = tuple(f"{obs.action_type}/{obs.status}" for obs in memory.observations)

        # files
        files_inspected: list[str] = []
        tests_run: list[str] = []
        for obs in memory.observations:
            if obs.action_type in {"read_file", "search_repo", "retrieve_context", "inspect_inventory"}:
                files_inspected.extend(obs.paths)
            if obs.action_type == "run_tests":
                tests_run.append(obs.summary)
        files_inspected = list(dict.fromkeys(files_inspected))

        # rollback
        rollback_performed = any(
            "rollback" in str(event.get("event_type", "")).lower() for event in job.execution_trace
        )

        completion_eval = artifacts.get("completion_evaluation")
        confidence = 0.0
        if isinstance(completion_eval, dict):
            confidence = float(completion_eval.get("confidence", 0.0) or 0.0)
        if not confidence:
            confidence = verification.confidence

        return MissionReport(
            job_id=job.job_id,
            objective=job.objective,
            final_status=final_status,
            summary=summary,
            actions_executed=actions_executed,
            files_inspected=tuple(files_inspected[:20]),
            files_modified=modified_paths_from_memory(memory)[:20],
            tests_run=tuple(tests_run),
            success_criteria=verification.success_criteria,
            evidence=verification.evidence[:20],
            risks_remaining=tuple(str(item) for item in artifacts.get("risks", []) or [] if isinstance(item, str)),
            rollback_performed=rollback_performed,
            next_recommendation=verification.recommended_next_action,
            confidence=round(confidence, 4),
            generated_at=datetime.now().isoformat(timespec="seconds"),
        )

    @staticmethod
    def _map_status(job, verification) -> Literal["COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "CANCELLED"]:
        from nexo.jobs import JobStatus

        status = job.status
        if status == JobStatus.COMPLETED.value:
            if verification.status == "pass":
                return "COMPLETED"
            return "PARTIAL"
        if status == JobStatus.FAILED.value:
            return "FAILED"
        if status == JobStatus.CANCELLED.value:
            return "CANCELLED"
        if status == JobStatus.BLOCKED.value:
            return "BLOCKED"
        if verification.status == "pass":
            return "COMPLETED"
        if verification.failed_criteria:
            return "PARTIAL"
        return "BLOCKED"


def _bullets(items: list[str]) -> list[str]:
    return [f"- {redact_sensitive_text(item, 500)}" for item in items if str(item).strip()]


def _conflicts_from_artifacts(artifacts: dict) -> list[dict[str, object]]:
    raw = artifacts.get("mission_conflicts") if isinstance(artifacts, dict) else None
    if not isinstance(raw, list):
        single = artifacts.get("conflict_resolution") if isinstance(artifacts, dict) else None
        raw = [single] if isinstance(single, dict) else []
    return [_redacted_report_payload(dict(item), max_string_chars=800) for item in raw if isinstance(item, dict)]


def _conflict_lines(conflicts: list[dict[str, object]]) -> list[str]:
    lines: list[str] = []
    for item in conflicts[:10]:
        conflict_id = str(item.get("conflict_id", ""))
        state = str(item.get("state", ""))
        strategy = str(item.get("strategy", "") or item.get("resolution", ""))
        targets = ", ".join(str(path) for path in item.get("affected_targets", []) or item.get("targets", []) or [])
        owners = ", ".join(
            str(job_id) for job_id in item.get("conflicting_job_ids", []) or item.get("blocking_job_ids", []) or []
        )
        reason = str(item.get("resolution_reason", "") or item.get("reason", ""))
        summary = f"{conflict_id}: state={state or 'n/a'} strategy={strategy or 'n/a'}"
        if targets:
            summary += f" targets={targets}"
        if owners:
            summary += f" owners={owners}"
        if reason:
            summary += f" reason={reason}"
        lines.append(f"- {redact_sensitive_text(summary, 700)}")
        merge_plan = item.get("merge_plan")
        if isinstance(merge_plan, dict):
            lines.append(
                f"- merge_plan {conflict_id}: can_auto_apply={bool(merge_plan.get('can_auto_apply', False))} "
                f"required_approvals={', '.join(str(x) for x in merge_plan.get('required_approvals', []) or []) or 'ninguna'}"
            )
    return lines


def _validation_level_lines(artifacts: dict) -> list[str]:
    payload = artifacts.get("validation_level") if isinstance(artifacts, dict) else None
    if not isinstance(payload, dict):
        return ["- Sin nivel de validacion registrado."]
    lines = [
        f"- Nivel exigido: {payload.get('required_level_label', 'desconocido')}",
        f"- Motivo: {redact_sensitive_text(str(payload.get('level_reason', '')), 400)}",
        f"- Satisfecho: {'si' if payload.get('satisfied') else 'no'}",
    ]
    missing = payload.get("missing") or []
    if missing:
        lines.append("- Evidencia faltante:")
        lines.extend(f"  - {redact_sensitive_text(str(m), 300)}" for m in missing)
    evidence = payload.get("evidence") or []
    if evidence:
        lines.append("- Evidencia recolectada:")
        lines.extend(f"  - {redact_sensitive_text(str(e), 300)}" for e in evidence)
    return lines


def _test_diagnosis_lines(artifacts: dict) -> list[str]:
    payload = artifacts.get("last_test_diagnosis") if isinstance(artifacts, dict) else None
    if not isinstance(payload, dict):
        return ["- Sin diagnostico de fallos de tests registrado."]
    outcome = str(payload.get("outcome", ""))
    lines = [
        f"- Outcome: {outcome or 'desconocido'} (returncode={payload.get('returncode', '?')})",
        f"- Conteos: {payload.get('failed', 0)} failed / {payload.get('errors', 0)} errors / {payload.get('passed', 0)} passed",
    ]
    failures = payload.get("failures") or []
    if not isinstance(failures, list) or not failures:
        lines.append("- Sin fallos estructurados aislados.")
        return lines
    lines.append("- Fallos diagnosticados:")
    for item in failures[:8]:
        if not isinstance(item, dict):
            continue
        loc = str(item.get("probable_file", "") or "?")
        line_no = item.get("probable_line")
        if line_no:
            loc = f"{loc}:{line_no}"
        test_ref = str(item.get("test_id", "") or "")
        ref = f" [{test_ref}]" if test_ref else ""
        error_type = str(item.get("error_type", "") or "Fallo")
        message = redact_sensitive_text(str(item.get("message", "")), 200)
        hypothesis = redact_sensitive_text(str(item.get("root_cause_hypothesis", "")), 200)
        lines.append(f"  - {error_type} en {loc}{ref}: {message}")
        if hypothesis:
            lines.append(f"    hipotesis: {hypothesis}")
    return lines


def _agent_profile_lines(artifacts: dict) -> list[str]:
    raw_profiles = artifacts.get("agent_profiles") if isinstance(artifacts, dict) else None
    if not isinstance(raw_profiles, list):
        return []
    lines: list[str] = []
    for item in raw_profiles[:8]:
        if not isinstance(item, dict):
            continue
        name = redact_sensitive_text(str(item.get("name", "")), 120)
        risk = redact_sensitive_text(str(item.get("risk_profile", "")), 80)
        validation = item.get("validation_level", "")
        if name:
            lines.append(f"- {name} (risk_profile={risk or 'n/a'}, validation_level={validation or 'n/a'})")
    return lines


def _subagent_receipts_for_report(data_dir: Path, job, artifacts: dict) -> list[dict[str, object]]:
    from nexo.runtime.storage import JobStore
    from nexo.subagent_acceptance import normalize_subagent_receipt, redact_surface_value

    jobs_dir = data_dir / "jobs"
    if jobs_dir.is_dir():
        try:
            records = MissionVerifier().read_delegation_receipts(JobStore(jobs_dir), job)
            if records:
                return [redact_surface_value(record, limit=800) for record in records]
        except (OSError, ValueError, KeyError):
            pass
    raw_results = artifacts.get("subagent_results") if isinstance(artifacts, dict) else None
    if isinstance(raw_results, list) and raw_results:
        normalized = [normalize_subagent_receipt(item) for item in raw_results if isinstance(item, dict)]
        if normalized:
            return [
                redact_surface_value(
                    {"contract": None, "legacy": all(r.get("legacy") for r in normalized), "tasks": normalized},
                    limit=800,
                )
            ]
    return []


def _subagent_receipt_lines(records: list[dict[str, object]]) -> list[str]:
    from nexo.subagent_acceptance import redact_surface_text

    lines: list[str] = []
    for record in records[:12]:
        contract = record.get("contract")
        if isinstance(contract, dict):
            lines.append(
                redact_surface_text(
                    f"- Contrato {contract.get('delegation_id', '')} (base_revision={contract.get('base_revision', '')})",
                    400,
                )
            )
        tasks = record.get("tasks")
        if not isinstance(tasks, list):
            continue
        for task in tasks[:16]:
            if not isinstance(task, dict):
                continue
            covered = ", ".join(str(x) for x in (task.get("covered_requirement_ids") or []) or ()) or "ninguno"
            missing = ", ".join(str(x) for x in (task.get("missing_requirement_ids") or []) or ()) or "ninguno"
            refs = ", ".join(str(x) for x in (task.get("evidence_refs") or []) or ()) or "sin referencias"
            legacy_note = " [registro historico sin contrato ni acreditacion del padre]" if task.get("legacy") else ""
            lines.append(
                redact_surface_text(
                    f"- {task.get('role', '?')} ({task.get('task_id', '?')}): "
                    f"status={task.get('status', '?')} entrega={task.get('delivery_state', '?')} "
                    f"veredicto={task.get('parent_verdict', '?')} acreditado={bool(task.get('accredited', False))} "
                    f"cubiertos=[{covered}] faltantes=[{missing}] evidencia=[{refs}]{legacy_note}",
                    600,
                )
            )
    return lines


def _patch_record_lines(artifacts: dict, job) -> list[str]:
    payload = artifacts.get("validation_level") if isinstance(artifacts, dict) else None
    patch_ids = payload.get("patch_ids") if isinstance(payload, dict) else None
    rollbacks = [
        str(event.get("reason", "rollback"))
        for event in job.execution_trace
        if "rollback" in str(event.get("event_type", "")).lower()
    ]
    lines: list[str] = []
    if patch_ids:
        lines.append(f"- Patches registrados: {', '.join(str(p) for p in patch_ids)}")
    else:
        lines.append("- Sin PatchRecord persistido para esta mision.")
    if rollbacks:
        lines.append("- Rollbacks registrados:")
        lines.extend(f"  - {redact_sensitive_text(r, 300)}" for r in rollbacks[-10:])
    else:
        lines.append("- Sin rollbacks registrados.")
    return lines


def _decisions_from_job(job) -> list[str]:
    decisions: list[str] = []
    for event in job.execution_trace:
        event_type = str(event.get("event_type", ""))
        reason = str(event.get("reason", ""))
        if event_type in {"decision_made", "transition", "checkpoint", "objective_incomplete", "actions_appended"}:
            text = f"{event_type}: {reason}".strip(": ")
            if text:
                decisions.append(text)
    return decisions[-20:]


def _safe_diff_summary(job) -> str:
    patch = _safe_diff_patch(job)
    if patch.startswith("# No"):
        return patch
    lines = [line for line in patch.splitlines() if line.startswith(("--- ", "+++ ", "@@", "+", "-"))]
    return "\n".join(lines[:40]) if lines else "Diff seguro generado en safe_diff.patch."


def _safe_diff_patch(job) -> str:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    raw = artifacts.get("safe_diff_patch") or artifacts.get("diff") or ""
    if isinstance(raw, str) and raw.strip():
        return redact_sensitive_text(raw, 20000)
    proposed = artifacts.get("proposed_patch") or job.pending_patch
    if isinstance(proposed, dict):
        changes = proposed.get("changes", [])
        if isinstance(changes, list) and changes:
            lines = ["# Safe diff redacted from structured patch artifacts"]
            for change in changes:
                if not isinstance(change, dict):
                    continue
                path = str(change.get("path", "unknown"))
                operation = str(change.get("operation", "replace"))
                content = redact_sensitive_text(str(change.get("content", "")), 1200)
                lines.extend(
                    [
                        f"--- a/{path}",
                        f"+++ b/{path}",
                        f"@@ operation={operation}",
                        content or "[contenido no disponible]",
                    ]
                )
            return "\n".join(lines)
    modified_paths = modified_paths_from_memory(memory_from_job(job))
    if modified_paths:
        return (
            "# No hay diff textual seguro disponible.\n# Archivos modificados con evidencia de escritura:\n"
            + "\n".join(f"# - {path}" for path in modified_paths)
        )
    return "# No hubo cambios de archivos registrados para esta mision.\n"


def _write_timeline(target: Path, events: tuple[dict[str, object], ...]) -> None:
    lines = [json.dumps(_redacted_event(event), ensure_ascii=False) for event in events]
    atomic_write_text(target, "\n".join(lines) + ("\n" if lines else ""))


def _redacted_event(event: dict[str, object]) -> dict[str, object]:
    redacted: dict[str, object] = {}
    for key, value in event.items():
        if isinstance(value, str):
            redacted[key] = redact_sensitive_text(value, 1200)
        elif isinstance(value, dict):
            redacted[key] = _redacted_report_payload(
                {
                    str(inner_key): inner_value
                    for inner_key, inner_value in value.items()
                    if str(inner_key).lower() not in SENSITIVE_PAYLOAD_KEYS
                },
                max_string_chars=600,
            )
        elif isinstance(value, list):
            redacted[key] = [_redacted_report_payload(item, max_string_chars=400) for item in value[:30]]
        else:
            redacted[key] = value
    return redacted


def _redacted_report_payload(value: object, *, max_string_chars: int = 1200) -> object:
    # NX-11: wrapper del traversal canonico; las claves censuradas viven en
    # redaction.SENSITIVE_PAYLOAD_KEYS (una fuente de verdad para todos los sinks).
    return redact_payload_tree(value, max_list_items=100, max_chars=max_string_chars)
