"""Bounded read-only projections for the conversation's mission cards."""

from __future__ import annotations

import re
from typing import Any

from nexo.bridge.mission_projection import linked_job, read_index
from nexo.commands.proc_commands import list_background_processes
from nexo.redaction import redact_sensitive_text

MAX_ROWS = 24
_PERSONAL_PATH = re.compile(r'(?:[A-Za-z]:[\\/]|/(?:home|Users|root)/)[^\r\n"<>]*')


def _text(value: object, limit: int = 600) -> str:
    text = redact_sensitive_text(str(value or ""))
    return _PERSONAL_PATH.sub("[ruta local]", text)[:limit]


def _result(
    kind: str,
    rows: list[dict[str, Any]],
    *,
    available: bool = True,
    reason: str | None = None,
    truncated: bool = False,
    job_id: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "available": available,
        "reason": reason,
        "truncated": truncated,
        "job_id": job_id,
        "rows": rows,
    }


def subagents(session: Any, mission_id: str | None = None) -> dict[str, Any]:
    engine = session.engine
    runtime = getattr(engine, "agent_runtime", None)
    if runtime is None:
        return _result("subagents", [], available=False, reason="runtime_unavailable")
    limited = False
    if mission_id is not None:
        live = session.live_mission()
        known = any(row["mission_id"] == mission_id for row in read_index(engine, session.conversation_id))
        if not known and not (isinstance(live, dict) and live.get("mission_id") == mission_id):
            raise ValueError("La mision no pertenece a esta conversacion")
        job = linked_job(runtime, mission_id)
    else:
        jobs = sorted(runtime.list_jobs(), key=lambda item: item.updated_at, reverse=True)
        limited = len(jobs) > 100
        job = next((item for item in jobs[:100] if item.artifacts.get("subagent_results")), None)
    if job is None:
        return _result("subagents", [], truncated=limited)
    raw = job.artifacts.get("subagent_results", [])
    if not isinstance(raw, list):
        return _result("subagents", [], available=False, reason="invalid_records")
    proposed = job.artifacts.get("subagent_proposed_patches", [])
    proposed_ids = (
        {item["task_id"] for item in proposed if isinstance(item, dict) and isinstance(item.get("task_id"), str)}
        if isinstance(proposed, list)
        else set()
    )
    rows = []
    invalid = False
    for item in raw[:MAX_ROWS]:
        if not isinstance(item, dict):
            invalid = True
            continue
        verdict = item.get("parent_verdict")
        raw_state = item.get("status")
        if verdict == "rejected":
            state = "failed"
        elif isinstance(raw_state, str) and raw_state in {
            "pending",
            "running",
            "completed",
            "blocked",
            "failed",
            "cancelled",
        }:
            state = raw_state
        else:
            state = "unknown"
        raw_summary = str(item.get("summary") or "")
        if isinstance(verdict, str) and verdict in {"accepted", "rejected", "pending", "legacy_unaccredited"}:
            tag = f"[veredicto={verdict}] "
            summary_input = tag + raw_summary if not raw_summary.startswith(tag) else raw_summary
        elif (
            raw_state == "completed"
            and "delivery_state" not in item
            and "delegation_id" not in item
            and "contract_id" not in item
        ):
            tag = "[veredicto=legacy_unaccredited] "
            summary_input = tag + raw_summary if not raw_summary.startswith(tag) else raw_summary
        else:
            summary_input = raw_summary
        rows.append(
            {
                "task_id": _text(item.get("task_id"), 128),
                "role": _text(item.get("role"), 80),
                "state": state,
                "summary": _text(summary_input),
                "proposed_patch": isinstance(item.get("task_id"), str) and item.get("task_id") in proposed_ids,
            }
        )
    return _result(
        "subagents",
        rows,
        reason="some_records_unavailable" if invalid else None,
        truncated=len(raw) > MAX_ROWS,
        job_id=_text(job.job_id, 128),
    )


def processes(session: Any) -> dict[str, Any]:
    runner = getattr(session.engine, "shell_runner", None)
    if runner is None:
        return _result("processes", [], available=False, reason="runner_unavailable")
    raw = list_background_processes(runner)
    rows = []
    for item in raw[:MAX_ROWS]:
        state = item.get("status")
        if state not in {"running", "exited", "cancelled", "failed"}:
            state = "unknown"
        code = item.get("returncode")
        rows.append(
            {
                "id": _text(item.get("proc_id"), 128),
                "command": _text(item.get("command")),
                "state": state,
                "exit_code": code if type(code) is int else None,
                "log_tail": _text(item.get("log_tail"), 2000),
            }
        )
    return _result("processes", rows, truncated=len(raw) > MAX_ROWS)


def patches(session: Any) -> dict[str, Any]:
    store = getattr(getattr(session.engine, "patcher", None), "record_store", None)
    if store is None:
        return _result("patches", [], available=False, reason="records_unavailable")
    # Never enumerate the project-wide patch store: only ids observed by this session.
    observed = tuple(reversed(session.observed_patches()))
    rows = []
    missing = False
    for patch_id, _turn_id, _details in observed[:MAX_ROWS]:
        try:
            record = store.get(patch_id)
        except (OSError, ValueError, KeyError):
            record = None
        if record is None:
            missing = True
            continue
        validation = str(record.validation_result).lower()
        validation = (
            "passed"
            if validation in {"pass", "passed", "ok"}
            else "failed"
            if validation in {"fail", "failed", "revise"}
            else "pending"
            if validation == "pending"
            else "unknown"
        )
        rows.append(
            {
                "patch_id": _text(record.patch_id, 128),
                "applied_at": _text(record.timestamp, 80),
                "file_count": len(record.affected_paths),
                "validation": validation,
                "rollback_status": record.rollback_status
                if record.rollback_status in {"none", "rolled_back", "rollback_failed"}
                else "unknown",
            }
        )
    return _result(
        "patches", rows, reason="some_records_unavailable" if missing else None, truncated=len(observed) > MAX_ROWS
    )
