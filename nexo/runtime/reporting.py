from __future__ import annotations

from typing import TYPE_CHECKING

from nexo.job_memory import memory_from_job, modified_paths_from_memory
from nexo.jobs import ACTIVE_JOB_STATUSES, AgentJob, JobStatus
from nexo.mission_todo import progress_for_todos, update_todos_for_job
from nexo.redaction import redact_sensitive_text
from nexo.reporting import ReportGenerator
from nexo.runtime.execution import JobExecutor
from nexo.runtime.state import RuntimeSnapshot

if TYPE_CHECKING:
    from nexo.runtime.scheduler import RuntimeScheduler
    from nexo.runtime.storage import JobStore


def _risk_summary_for_job(job: AgentJob) -> str:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    pending = artifacts.get("pending_action")
    if isinstance(pending, dict):
        risk = str(pending.get("risk_class", "") or "approval_required")
        reason = str(pending.get("no_auto_approval_reason", "") or "")
        return f"{risk}: {reason}".strip(": ")
    risks = artifacts.get("risks")
    if isinstance(risks, list) and risks:
        return ", ".join(str(item) for item in risks[:3])
    actions = artifacts.get("actions")
    if isinstance(actions, list):
        risk_classes = [
            str(item.get("risk_class", ""))
            for item in actions
            if isinstance(item, dict) and str(item.get("risk_class", ""))
        ]
        if risk_classes:
            return ", ".join(dict.fromkeys(risk_classes))
    return "sin riesgos registrados"


class RuntimeReportingMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (AgentRuntime).
        job_store: JobStore
        scheduler: RuntimeScheduler
        active_job_id: str
        last_tick_at: str
        last_error: str

        # Metodo aportado por un mixin hermano (RuntimeProductStateMixin).
        @staticmethod
        def _enrich_product_state(job: AgentJob) -> AgentJob: ...

    def _attach_mission_report(self, job: AgentJob) -> AgentJob:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        if artifacts.get("mission_report_path"):
            return job
        verification_payload = artifacts.get("mission_verification")
        verification = None
        if isinstance(verification_payload, dict):
            try:
                from nexo.mission_verification import MissionVerificationReport, SuccessCriterion

                verification = MissionVerificationReport(
                    objective=str(verification_payload.get("objective", job.objective)),
                    success_criteria=tuple(
                        SuccessCriterion(
                            criterion_id=str(item.get("criterion_id", "")),
                            description=str(item.get("description", "")),
                            required=bool(item.get("required", True)),
                            passed=bool(item.get("passed", False)),
                            evidence=tuple(str(e) for e in item.get("evidence", []) or ()),
                        )
                        for item in verification_payload.get("success_criteria", []) or ()
                        if isinstance(item, dict)
                    ),
                    passed_criteria=tuple(str(item) for item in verification_payload.get("passed_criteria", []) or ()),
                    failed_criteria=tuple(str(item) for item in verification_payload.get("failed_criteria", []) or ()),
                    evidence=tuple(str(item) for item in verification_payload.get("evidence", []) or ()),
                    confidence=float(verification_payload.get("confidence", 0.0) or 0.0),
                    status=str(verification_payload.get("status", "")),
                    recommended_next_action=str(verification_payload.get("recommended_next_action", "")),
                )
            except Exception:
                verification = None
        path = ReportGenerator(data_dir=self.job_store.jobs_dir.parent, workflow_store=None).generate_mission_report(
            job,
            verification=verification,
        )
        return job.with_runtime_payload(
            artifacts={
                "mission_report_path": str(path),
                "mission_report_dir": str(path.parent),
            }
        )

    def get_status(self) -> RuntimeSnapshot:
        jobs = self.job_store.list()
        running_count = sum(
            job.status
            in {
                JobStatus.PLANNING.value,
                JobStatus.RUNNING.value,
                JobStatus.VALIDATING.value,
                JobStatus.REPAIRING.value,
            }
            for job in jobs
        )
        active_job = self._active_status_job(jobs)
        detail = self._snapshot_detail(active_job) if active_job else {}
        return RuntimeSnapshot(
            active_job_id=active_job.job_id if active_job else self.active_job_id,
            active_objective=str(detail.get("active_objective", "")),
            active_status=str(detail.get("active_status", "")),
            active_phase=str(detail.get("active_phase", "")),
            active_mode=str(detail.get("active_mode", "")),
            active_plan=tuple(str(item) for item in detail.get("active_plan", ()) or ()),
            mission_todos=tuple(dict(item) for item in detail.get("mission_todos", ()) or () if isinstance(item, dict)),
            progress_percent=int(detail.get("progress_percent", 0) or 0),
            next_action=str(detail.get("next_action", "")),
            last_event=str(detail.get("last_event", "")),
            files_read=tuple(str(item) for item in detail.get("files_read", ()) or ()),
            files_modified=tuple(str(item) for item in detail.get("files_modified", ()) or ()),
            tests_run=tuple(str(item) for item in detail.get("tests_run", ()) or ()),
            validation_status=str(detail.get("validation_status", "")),
            confidence=float(detail.get("confidence", 0.0) or 0.0),
            report_path=str(detail.get("report_path", "")),
            blocked_reason=str(detail.get("blocked_reason", "")),
            recommended_next_action=str(detail.get("recommended_next_action", "")),
            risk_summary=str(detail.get("risk_summary", "")),
            pending_approvals_count=sum(
                job.status == JobStatus.AWAITING_APPROVAL.value or job.requires_approval for job in jobs
            ),
            can_continue=bool(detail.get("can_continue", False)),
            artifacts_path=str(detail.get("artifacts_path", "")),
            queued_count=sum(job.status == JobStatus.QUEUED.value for job in jobs),
            running_count=running_count,
            blocked_count=sum(job.status == JobStatus.BLOCKED.value for job in jobs),
            completed_count=sum(job.status == JobStatus.COMPLETED.value for job in jobs),
            last_tick_at=self.last_tick_at,
            last_error=redact_sensitive_text(self.last_error, 600),
        )

    def _active_status_job(self, jobs: tuple[AgentJob, ...]) -> AgentJob | None:
        if self.active_job_id:
            for job in jobs:
                if job.job_id == self.active_job_id and job.status in ACTIVE_JOB_STATUSES:
                    return job
        selected = self.scheduler.select_next(jobs)
        if selected:
            return selected
        active = [job for job in jobs if job.status in ACTIVE_JOB_STATUSES]
        if active:
            return sorted(active, key=lambda item: item.updated_at, reverse=True)[0]
        return None

    def _snapshot_detail(self, job: AgentJob) -> dict[str, object]:
        memory = memory_from_job(job)
        job = self._enrich_product_state(job)
        actions = JobExecutor._actions_for(job)
        next_action = next(
            (action.action_type for action in actions if action.status in {"pending", "awaiting_approval"}), ""
        )
        plan_actions = tuple(action.action_type for action in actions[:6])
        task_state = job.task_state if isinstance(job.task_state, dict) else {}
        evaluation = job.artifacts.get("completion_evaluation") if isinstance(job.artifacts, dict) else None
        verification = job.artifacts.get("mission_verification") if isinstance(job.artifacts, dict) else None
        validation_status = ""
        confidence = 0.0
        recommended_next_action = ""
        if isinstance(evaluation, dict):
            validation_status = str(evaluation.get("status", ""))
            confidence = float(evaluation.get("confidence", 0.0) or 0.0)
            recommended_next_action = str(evaluation.get("next_recommended_action", "") or "")
        elif task_state:
            validation_status = str(task_state.get("status", ""))
        if isinstance(verification, dict):
            validation_status = str(verification.get("status", validation_status))
            confidence = float(verification.get("confidence", confidence) or confidence)
            recommended_next_action = str(
                verification.get("recommended_next_action", recommended_next_action) or recommended_next_action
            )
        files_read: list[str] = []
        tests_run: list[str] = []
        for observation in memory.observations:
            if observation.action_type in {"read_file", "search_repo", "retrieve_context", "inspect_inventory"}:
                files_read.extend(observation.paths)
            if observation.action_type == "run_tests":
                tests_run.append(observation.summary)
        last_event = ""
        if job.execution_trace:
            event = job.execution_trace[-1]
            last_event = f"{event.get('event_type', '')}: {event.get('reason', '')}".strip(": ")
        return {
            "active_objective": job.objective,
            "active_status": job.status,
            "active_phase": str(task_state.get("current_step", "")) or job.status,
            "active_mode": str(job.artifacts.get("mission_mode", "")) if isinstance(job.artifacts, dict) else "",
            "active_plan": tuple(str(job.plan.get("summary", "")) for _ in range(1))
            if isinstance(job.plan, dict) and job.plan.get("summary")
            else plan_actions,
            "mission_todos": tuple(job.artifacts.get("mission_todos", ()) if isinstance(job.artifacts, dict) else ()),
            "progress_percent": progress_for_todos(update_todos_for_job(job))["percent"],
            "next_action": next_action,
            "last_event": last_event,
            "files_read": tuple(dict.fromkeys(files_read)),
            "files_modified": modified_paths_from_memory(memory),
            "tests_run": tuple(tests_run),
            "validation_status": validation_status,
            "confidence": confidence,
            "report_path": str(job.artifacts.get("mission_report_path", "")) if isinstance(job.artifacts, dict) else "",
            "blocked_reason": job.blocked_reason,
            "recommended_next_action": recommended_next_action
            or ("resolver aprobacion pendiente" if job.status == JobStatus.AWAITING_APPROVAL.value else ""),
            "risk_summary": _risk_summary_for_job(job),
            "can_continue": job.status
            in {
                JobStatus.QUEUED.value,
                JobStatus.PLANNING.value,
                JobStatus.RUNNING.value,
                JobStatus.VALIDATING.value,
                JobStatus.REPAIRING.value,
                JobStatus.BLOCKED.value,
            },
            "artifacts_path": str(self.job_store._path_for(job.job_id)),
        }
