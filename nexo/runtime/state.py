from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeSnapshot:
    active_job_id: str = ""
    active_objective: str = ""
    active_status: str = ""
    active_phase: str = ""
    active_mode: str = ""
    active_plan: tuple[str, ...] = ()
    mission_todos: tuple[dict[str, object], ...] = ()
    progress_percent: int = 0
    next_action: str = ""
    last_event: str = ""
    files_read: tuple[str, ...] = ()
    files_modified: tuple[str, ...] = ()
    tests_run: tuple[str, ...] = ()
    validation_status: str = ""
    confidence: float = 0.0
    report_path: str = ""
    blocked_reason: str = ""
    recommended_next_action: str = ""
    risk_summary: str = ""
    pending_approvals_count: int = 0
    can_continue: bool = False
    artifacts_path: str = ""
    # Hint del puerto por defecto: el runtime NO verifica que el server HTTP
    # este activo ni en que puerto corre (puede diferir con --http-port). Se
    # publica como pista, no como URL garantizada (NEXO-AUDIT-025).
    dashboard_url_hint: str = "http://127.0.0.1:7654/dashboard"
    queued_count: int = 0
    running_count: int = 0
    blocked_count: int = 0
    completed_count: int = 0
    last_tick_at: str = ""
    last_error: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "active_job_id": self.active_job_id,
            "active_objective": self.active_objective,
            "active_status": self.active_status,
            "active_phase": self.active_phase,
            "active_mode": self.active_mode,
            "active_plan": list(self.active_plan),
            "mission_todos": list(self.mission_todos),
            "progress_percent": self.progress_percent,
            "next_action": self.next_action,
            "last_event": self.last_event,
            "files_read": list(self.files_read),
            "files_modified": list(self.files_modified),
            "tests_run": list(self.tests_run),
            "validation_status": self.validation_status,
            "confidence": self.confidence,
            "report_path": self.report_path,
            "blocked_reason": self.blocked_reason,
            "recommended_next_action": self.recommended_next_action,
            "risk_summary": self.risk_summary,
            "pending_approvals_count": self.pending_approvals_count,
            "can_continue": self.can_continue,
            "artifacts_path": self.artifacts_path,
            "dashboard_url_hint": self.dashboard_url_hint,
            "queued_count": self.queued_count,
            "running_count": self.running_count,
            "blocked_count": self.blocked_count,
            "completed_count": self.completed_count,
            "last_tick_at": self.last_tick_at,
            "last_error": self.last_error,
        }
