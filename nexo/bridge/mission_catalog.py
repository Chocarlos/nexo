"""Read-only global mission catalogue and bounded, redacted downloadable reports."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from nexo.autonomy import load_mission
from nexo.bridge.mission_projection import _settled, linked_job, project_mission, read_index
from nexo.conversation_catalog import ConversationCatalog
from nexo.redaction import redact_sensitive_text

MAX_REFERENCES = 10_000
MAX_REPORT_CHARS = 48_000
MAX_MISSION_FILE_BYTES = 2 * 1024 * 1024


def _load(
    engine: Any,
    conversation_id: str,
    row: Mapping[str, str],
    live: Any = None,
    active_jobs: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    mission_id = row["mission_id"]
    job = linked_job(getattr(engine, "agent_runtime", None), mission_id)
    resumed = job is not None and any(
        event.get("event_type") == "resume_requested" or event.get("reason") == "resume solicitado"
        for event in job.execution_trace
    )
    job_boundary = job is not None and job.status in {
        "cancelled",
        "failed",
        "blocked",
        "awaiting_approval",
        "awaiting_user_decision",
    }
    if not resumed and not job_boundary and isinstance(live, dict) and live.get("mission_id") == mission_id:
        return live
    store = getattr(engine, "conversation_scope_store", None)
    if store is None:
        return None
    directory = Path(row["missions_dir"]).resolve()
    root = Path(store.data_root).resolve()
    path = directory / f"{mission_id}.json"
    # Never derive read authority from the private index alone.
    if not directory.is_relative_to(root) or not path.resolve().is_relative_to(directory):
        return None
    try:
        if path.stat().st_size > MAX_MISSION_FILE_BYTES:
            return None
        mission = load_mission(directory, mission_id)
    except (OSError, ValueError, TypeError):
        return None
    if mission is None or mission.mission_id != mission_id:
        return None
    view = _settled(project_mission(mission, job, turn_id=row["turn_id"], active=False))
    if resumed and job is not None:
        view["status"] = {"queued": "planning", "running": "executing", "awaiting_user_decision": "blocked"}.get(
            job.status, job.status
        )
        view["phase"] = job.status
        view["active"] = job.job_id in active_jobs and job.status in {
            "queued",
            "planning",
            "running",
            "validating",
            "repairing",
        }
        view["updated_at"] = job.updated_at
    return view


def mission_catalog(engine: Any, sessions: Iterable[Any] = (), *, offset: int = 0, limit: int = 20) -> dict[str, Any]:
    if type(offset) is not int or not 0 <= offset <= MAX_REFERENCES:
        raise ValueError("offset de misiones invalido")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit de misiones invalido")
    store = getattr(engine, "conversation_scope_store", None)
    if store is None:
        raise ValueError("El catalogo de conversaciones no esta disponible")
    loaded = {session.conversation_id: session for session in sessions}
    references: list[tuple[Any, dict[str, str]]] = []
    truncated = False
    for conversation in ConversationCatalog(store).list(include_archived=True):
        for row in reversed(read_index(engine, conversation.conversation_id)):
            if len(references) == MAX_REFERENCES:
                truncated = True
                break
            references.append((conversation, row))
        if truncated:
            break
    rows: list[dict[str, Any]] = []
    end = min(len(references), offset + limit)
    for conversation, row in references[offset:end]:
        session = loaded.get(conversation.conversation_id)
        owner_engine = session.engine if session is not None else engine
        live = session.live_mission() if session is not None else None
        mission = _load(
            owner_engine,
            conversation.conversation_id,
            row,
            live,
            session.continuation_jobs()
            if session is not None and callable(getattr(session, "continuation_jobs", None))
            else frozenset(),
        )
        if mission is None:
            continue
        rows.append(
            {
                "conversation_id": conversation.conversation_id,
                "conversation_title": redact_sensitive_text(conversation.title, 160),
                "archived": conversation.archived_at is not None,
                "mission_id": mission["mission_id"],
                "goal": mission["goal"],
                "status": mission["status"],
                "updated_at": mission["updated_at"],
                "active": mission["active"],
            }
        )
    return {
        "missions": rows,
        "next_offset": end if end < len(references) else None,
        "truncated": truncated,
    }


def _subagent_report_lines(engine: Any, mission_id: str) -> list[str]:
    job = linked_job(getattr(engine, "agent_runtime", None), mission_id)
    if job is None:
        return []
    runtime = getattr(engine, "agent_runtime", None)
    store = getattr(runtime, "job_store", None)
    from nexo.mission_verification import MissionVerifier
    from nexo.subagent_acceptance import normalize_subagent_receipt, redact_surface_text

    records: list[dict[str, Any]] = []
    if store is not None and callable(getattr(store, "list_delegations", None)):
        try:
            records = MissionVerifier().read_delegation_receipts(store, job)
        except (OSError, ValueError, KeyError):
            records = []
    if not records and isinstance(job.artifacts, dict) and isinstance(job.artifacts.get("subagent_results"), list):
        legacy = [
            normalize_subagent_receipt(item) for item in job.artifacts["subagent_results"] if isinstance(item, dict)
        ]
        if legacy:
            records = [{"contract": None, "legacy": True, "tasks": legacy}]
    lines: list[str] = []
    for record in records:
        contract = record.get("contract")
        if isinstance(contract, dict):
            lines.append(
                redact_surface_text(
                    f"- contrato={contract.get('delegation_id', '')} base_revision={contract.get('base_revision', '')}",
                    400,
                )
            )
        for task in record.get("tasks", []):
            if not isinstance(task, dict):
                continue
            covered = ", ".join(task.get("covered_requirement_ids", []) or ()) or "ninguno"
            missing = ", ".join(task.get("missing_requirement_ids", []) or ()) or "ninguno"
            refs = ", ".join(task.get("evidence_refs", []) or ()) or "sin referencias"
            note = " (registro historico sin acreditacion del padre)" if task.get("legacy") else ""
            lines.append(
                redact_surface_text(
                    f"- {task.get('role', '?')} ({task.get('task_id', '?')}): status={task.get('status', '?')} "
                    f"entrega={task.get('delivery_state', '?')} veredicto={task.get('parent_verdict', '?')} "
                    f"acreditado={bool(task.get('accredited', False))} cubiertos=[{covered}] faltantes=[{missing}] "
                    f"evidencia=[{refs}] patch_digest={task.get('patch_digest', '') or 'n/a'}{note}",
                    600,
                )
            )
    return lines


def mission_report(engine: Any, conversation_id: str, mission_id: str, live: Any = None) -> dict[str, Any]:
    if not isinstance(mission_id, str) or not 1 <= len(mission_id) <= 64:
        raise ValueError("Id de mision invalido")
    row = next((item for item in read_index(engine, conversation_id) if item["mission_id"] == mission_id), None)
    if row is None:
        raise ValueError("La mision no pertenece a esta conversacion")
    mission = _load(engine, conversation_id, row, live)
    if mission is None:
        raise ValueError("La mision no esta disponible")
    lines = ["# Informe resumido de mision", ""]
    for key in (
        "mission_id",
        "goal",
        "status",
        "phase",
        "started_at",
        "updated_at",
        "job_id",
        "summary",
        "blocked_reason",
    ):
        value = mission.get(key)
        if value is not None:
            lines.extend((f"## {key}", str(value), ""))
    for key in ("steps", "tree", "files_modified", "tests_run"):
        lines.extend((f"## {key}",))
        for item in mission.get(key, []):
            if isinstance(item, dict):
                lines.append("- " + " | ".join(str(item.get(name) or "") for name in ("state", "title", "detail")))
            else:
                lines.append(f"- {item}")
        lines.append("")
    subagent_lines = _subagent_report_lines(engine, mission_id)
    if subagent_lines:
        lines.extend(("## Subagentes y recibos de delegacion", *subagent_lines, ""))
    lines.append("Resumen acotado de la proyeccion del runtime; no incluye el registro completo de ejecucion.")
    content = redact_sensitive_text("\n".join(lines), MAX_REPORT_CHARS + 1)
    truncated = len(content) > MAX_REPORT_CHARS
    if truncated:
        content = content[:MAX_REPORT_CHARS] + "\n[Informe truncado]\n"
    return {"filename": f"nexo-mission-{mission_id}.md", "content": content, "truncated": truncated}


def resumable_job(engine: Any, conversation_id: str, mission_id: str) -> str:
    row = next((item for item in read_index(engine, conversation_id) if item["mission_id"] == mission_id), None)
    if row is None:
        raise ValueError("La mision no pertenece a esta conversacion")
    mission = _load(engine, conversation_id, row)
    job_id = mission.get("job_id") if mission else None
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("La mision no tiene un job reanudable")
    return job_id


def mission_snapshot(
    engine: Any, conversation_id: str, mission_id: str, active_jobs: frozenset[str]
) -> dict[str, Any] | None:
    row = next((item for item in read_index(engine, conversation_id) if item["mission_id"] == mission_id), None)
    return _load(engine, conversation_id, row, active_jobs=active_jobs) if row else None
