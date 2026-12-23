from __future__ import annotations

import json
import logging
import sys
import threading
from collections.abc import Callable, Iterable
from typing import cast
from urllib.parse import parse_qs

from nexo.contracts import ReasoningEffort
from nexo.diff_view import build_checkpoint_preview, build_checkpoints_view, build_diff_view
from nexo.git_workflow import resolve_managed_worktree_target, validate_worktree_ref
from nexo.http_contracts import (
    MAX_FIELD_CHARS,
    _job_events,
    _mission_detail,
    _safe_artifacts,
    _safe_conflict_payload,
    _string_tuple,
    _validation_payload,
)
from nexo.http_routes_context import resolve_mission_context
from nexo.input_validation import optional_bool
from nexo.job_model_routing import KNOWN_MODEL_ALIASES, effort_to_max_steps
from nexo.runtime.locking import RuntimeBusyError

# Maximum number of events returned in a single /events page. The cursor
# (`next_since_id`) advances by exactly the number of events delivered, so a
# polling client that echoes `next_since_id` keeps draining the backlog one
# bounded page at a time instead of loading the whole log per request.
_EVENTS_PAGE_LIMIT = 100
LOGGER = logging.getLogger(__name__)
# /events se sondea en bucle: un fallo persistente del store se avisa una vez
# por fuente y proceso (WARNING con traza) y despues solo en DEBUG.
_EVENTS_FAILURES_WARNED: set[str] = set()
_EVENTS_FAILURES_LOCK = threading.Lock()


def _log_events_failure(source: str, message: str) -> None:
    with _EVENTS_FAILURES_LOCK:
        first = source not in _EVENTS_FAILURES_WARNED
        _EVENTS_FAILURES_WARNED.add(source)
    if first:
        # Solo el tipo en WARNING: el texto de la excepcion podria arrastrar contenido.
        exc_type = sys.exc_info()[0]
        LOGGER.warning("%s (%s)", message, exc_type.__name__ if exc_type else "sin excepcion")
    LOGGER.debug(message, exc_info=True)


def _read_events_page(runtime, *, since_id: int, limit: int) -> tuple[list[dict[str, object]], int]:
    """Return one event page using `since_id` as an absolute JSONL row offset."""
    job_store = getattr(runtime, "job_store", None)
    events_store = getattr(job_store, "events_store", None)
    iter_rows = getattr(events_store, "iter_rows", None)
    if callable(iter_rows):
        page: list[dict[str, object]] = []
        seen = 0
        rows = cast(Callable[[], Iterable[dict[str, object]]], iter_rows)
        try:
            for event in rows():
                if seen >= since_id and len(page) < limit:
                    page.append(event)
                seen += 1
                if len(page) >= limit:
                    break
            next_since_id = since_id + len(page) if page else min(since_id, seen)
            return page, next_since_id
        except Exception:  # degrada sin romper el endpoint
            _log_events_failure("events_store", "No se pudo leer la pagina de eventos del runtime")
    recent = getattr(job_store, "recent_events", None)
    if callable(recent):
        try:
            recent_rows = cast(Callable[..., Iterable[dict[str, object]]], recent)
            page = list(recent_rows(limit=limit))
            return page, since_id + len(page)
        except Exception:  # pragma: no cover
            _log_events_failure("recent_events", "No se pudieron leer eventos recientes del runtime")
    return [], since_id


def dispatch_runtime_get(handler, parsed) -> bool:
    path = parsed.path
    if path in {"/jobs", "/missions"}:
        # SEC: el listado debe redactar artifacts igual que el detalle y /approvals.
        # _safe_job_dict solo quita pending_patch de nivel superior; _mission_detail
        # ademas aplica _safe_artifacts, evitando egresar proposed_patch (contenido
        # de archivos) y planner_raw_response crudos por la ruta de listado.
        handler._json(200, [_mission_detail(j) for j in handler.runtime.list_jobs()])
    elif path == "/approvals":
        handler._json(200, [_mission_detail(j) for j in handler.runtime.pending_approvals()])
    elif path == "/events":
        query = parse_qs(parsed.query)
        try:
            since_id = int((query.get("since_id") or ["0"])[0])
        except ValueError:
            since_id = 0
        if since_id < 0:
            since_id = 0
        # `since_id` is a monotonic absolute offset into the append-only event
        # log. The reader streams rows and exits once the page is full, avoiding
        # full-log materialization on every poll.
        page, next_since_id = _read_events_page(
            handler.runtime,
            since_id=since_id,
            limit=_EVENTS_PAGE_LIMIT,
        )
        handler._json(200, {"events": page, "next_since_id": next_since_id})
    elif path == "/tick":
        handler._json(405, {"error": "GET /tick no ejecuta mutaciones; usa POST /tick."})
    elif path == "/conflicts":
        query = parse_qs(parsed.query)
        job_id = str((query.get("job_id") or [""])[0]).strip() or None
        state = str((query.get("state") or [""])[0]).strip() or None
        conflicts = handler.runtime.list_conflicts(job_id=job_id, state=state)
        handler._json(200, [_safe_conflict_payload(item) for item in conflicts])
    elif path.startswith("/conflicts/"):
        conflict_id = path.rsplit("/", 1)[-1]
        try:
            conflict = handler.runtime.get_conflict(conflict_id)
        except FileNotFoundError as exc:
            handler._json(404, {"error": str(exc)})
            return True
        handler._json(200, _safe_conflict_payload(conflict))
    elif path.startswith("/missions/") or path.startswith("/jobs/"):
        _dispatch_job_detail_get(handler, parsed)
    elif path.startswith("/reports/"):
        handler._serve_report_file(path)
    else:
        return False
    return True


def _project_context_for(handler):
    getter = getattr(handler, "_tool_registry", None)
    registry = getter() if callable(getter) else getattr(handler, "tool_registry", None)
    project_context = getattr(registry, "project_context", None)
    if project_context is not None:
        return project_context
    runtime = getattr(handler, "runtime", None)
    executor = getattr(runtime, "executor", None)
    action_executor = getattr(executor, "action_executor", None)
    return getattr(action_executor, "project_context", None)


def _worktree_artifact_for_body(handler, body: dict) -> dict[str, object]:
    raw = body.get("worktree_name", "")
    embedded = body.get("worktree")
    if not raw and isinstance(embedded, dict):
        raw = embedded.get("name", embedded.get("slug", ""))
    elif not raw and isinstance(embedded, str):
        raw = embedded
    worktree_name = str(raw or "").strip()
    if not worktree_name:
        return {}
    project_context = _project_context_for(handler)
    profile = getattr(project_context, "profile", None)
    root_path = getattr(profile, "root_path", None)
    if root_path is None:
        raise ValueError("worktree_name requiere un workspace activo")
    safe_name = validate_worktree_ref(worktree_name, field="worktree_name")
    target = resolve_managed_worktree_target(root_path, safe_name)
    return {"worktree": {"name": target.name}}


def _dispatch_job_detail_get(handler, parsed) -> None:
    path = parsed.path
    parts = [item for item in path.split("/") if item]
    if len(parts) < 2:
        handler._json(404, {"error": "not found"})
        return
    job_id = parts[1]
    try:
        job = handler.runtime.get_job(job_id)
    except (FileNotFoundError, ValueError) as exc:
        handler._json(404, {"error": str(exc)})
        return
    if len(parts) == 2:
        handler._json(200, _mission_detail(job))
    elif len(parts) == 3 and parts[2] in {"events", "timeline"}:
        if parts[2] == "timeline":
            handler._json(200, handler._mission_timeline(job))
            return
        handler._json(200, {"job_id": job.job_id, "events": _job_events(job)})
    elif len(parts) == 3 and parts[2] == "artifacts":
        handler._json(200, {"job_id": job.job_id, "artifacts": _safe_artifacts(job.artifacts)})
    elif len(parts) == 3 and parts[2] == "validation":
        handler._json(200, _validation_payload(job))
    elif len(parts) == 3 and parts[2] == "conflicts":
        conflicts = handler.runtime.list_conflicts(job_id=job.job_id)
        handler._json(200, {"job_id": job.job_id, "conflicts": [_safe_conflict_payload(item) for item in conflicts]})
    elif len(parts) == 3 and parts[2] == "report":
        handler._serve_mission_report(job, parsed.query)
    elif len(parts) == 3 and parts[2] == "diff":
        handler._json(200, build_diff_view(job, project_context=_project_context_for(handler)))
    elif len(parts) == 3 and parts[2] == "checkpoints":
        handler._json(200, build_checkpoints_view(job))
    elif len(parts) == 5 and parts[2] == "checkpoints" and parts[4] == "preview":
        preview = build_checkpoint_preview(job, parts[3])
        if preview is None:
            handler._json(404, {"error": "checkpoint no encontrado"})
        else:
            handler._json(200, preview)
    else:
        handler._json(404, {"error": "not found"})


def dispatch_runtime_post(handler, parsed) -> bool:
    path = parsed.path
    if path in {"/jobs", "/missions"}:
        _dispatch_create_job_post(handler)
    elif path == "/tick":
        _dispatch_tick_post(handler)
    elif path.startswith("/conflicts/") and path.endswith("/resolve"):
        _dispatch_conflict_resolve_post(handler, path)
    elif path.startswith("/approvals/") or path.startswith("/missions/"):
        _dispatch_runtime_action_post(handler, path)
    else:
        return False
    return True


def _dispatch_create_job_post(handler) -> None:
    try:
        body = handler._read_body()
        mode = str(body.get("mode", body.get("mission_mode", "")))[:MAX_FIELD_CHARS]
        kind = str(body.get("kind", mode.lower() if mode else "task"))[:MAX_FIELD_CHARS]
        objective = str(body.get("objective", body.get("query", "")))[:MAX_FIELD_CHARS]
        input_query = str(body.get("query", body.get("objective", "")))[:MAX_FIELD_CHARS]
        priority = int(body.get("priority", 0))
        autonomous = optional_bool(body, "autonomous", default=False) or mode.lower() == "autonomous"
        affected_paths = _string_tuple(body.get("affected_paths"))
        metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
        lock_strategy = str(body.get("lock_strategy", body.get("strategy", "")))[:120]
        artifacts = {
            "mission_mode": mode.upper() if mode else "",
            "risk_profile": str(body.get("risk_profile", ""))[:120],
            "core_server_metadata": _safe_artifacts(metadata),
        }
        # Adjunta context items / @-mentions (GAP-NEXO-003): refs + preview redactado.
        artifacts.update(resolve_mission_context(handler, body))
        artifacts.update(_worktree_artifact_for_body(handler, body))
        # Controles model/effort por mision (GAP-NEXO-014). model_alias ya lo consume
        # model_alias_for_job; effort se traduce a max_decision_steps (lo consume
        # JobExecutor._max_steps_for) para que el control tenga efecto real.
        model_alias = str(body.get("model_alias", "")).strip()
        if model_alias:
            if model_alias not in KNOWN_MODEL_ALIASES:
                raise ValueError(f"model_alias invalido: {model_alias!r}")
            artifacts["model_alias"] = model_alias
        reasoning_effort = str(body.get("reasoning_effort", "")).strip()
        if reasoning_effort:
            effort = ReasoningEffort.from_value(reasoning_effort)
            if effort is None:
                raise ValueError(f"reasoning_effort invalido: {reasoning_effort!r}")
            artifacts["reasoning_effort"] = effort.value
            artifacts["max_decision_steps"] = effort_to_max_steps(effort)
        job = handler.runtime.create_job(
            kind=kind,
            objective=objective,
            input_query=input_query,
            priority=priority,
            autonomous=autonomous,
            affected_paths=affected_paths,
            artifacts=artifacts,
            lock_strategy=lock_strategy,
        )
        response = {
            "job_id": job.job_id,
            "status": job.status,
            "agent_profiles": job.artifacts.get("agent_profiles", []),
        }
        if isinstance(job.artifacts.get("worktree"), dict):
            response["worktree"] = job.artifacts["worktree"]
        if model_alias == "cloud_fallback":
            response["cloud_egress"] = {
                "requires_approval": True,
                "note": "el modelo cloud requiere aprobacion antes de cualquier egress; el gate real corre en model_caller",
            }
        handler._json(201, response)
    except (json.JSONDecodeError, ValueError) as exc:
        handler._json(400, {"error": str(exc)})


def _drain_post_body(handler) -> None:
    """Drena el cuerpo de un POST sin payload JSON util para evitar RST/WinError 10053."""
    discard = getattr(handler, "_discard_body", None)
    if callable(discard):
        discard()


def _dispatch_conflict_resolve_post(handler, path: str) -> None:
    parts = [item for item in path.split("/") if item]
    if len(parts) != 3:
        _drain_post_body(handler)
        handler._json(404, {"error": "not found"})
        return
    try:
        body = handler._read_body()
        strategy = str(body.get("strategy", "")).strip().lower()
        if not strategy:
            raise ValueError("strategy requerida")
        conflict = handler.runtime.resolve_conflict(
            parts[1],
            strategy=strategy,
            reason=str(body.get("reason", "")).strip(),
            approved=optional_bool(body, "approved", default=False),
            decision_source="http_api",
        )
        job = handler.runtime.get_job(conflict.blocked_job_id)
        handler._json(
            200,
            {
                "conflict": _safe_conflict_payload(conflict),
                "job_id": conflict.blocked_job_id,
                "job_status": job.status,
            },
        )
    except FileNotFoundError as exc:
        handler._json(404, {"error": str(exc)})
    except (json.JSONDecodeError, ValueError) as exc:
        handler._json(400, {"error": str(exc)})


def _cancel_mission(handler, job_id: str) -> None:
    """200 con el job cancelado; 202 `cancelling` si un tick largo retiene el lock del runtime."""
    try:
        job = handler.runtime.cancel_job(job_id)
    except (RuntimeBusyError, TimeoutError):
        # Sin lock (del runtime o del guard compartido del store) no se muta nada: solo se
        # registra la solicitud y el hilo del tick la aplica.
        job = handler.runtime.request_cancel_job(job_id)
        handler._json(202, {"job_id": job.job_id, "status": "cancelling"})
        return
    handler._json(200, {"job_id": job.job_id, "status": job.status})


def _dispatch_runtime_action_post(handler, path: str) -> None:
    parts = [item for item in path.split("/") if item]
    try:
        if len(parts) == 3 and parts[0] == "approvals" and parts[2] == "approve":
            body = handler._read_body()
            confirmation_token = str(body.get("confirmation_token", ""))[:MAX_FIELD_CHARS]
            pending = handler.runtime.get_job(parts[1])
            artifacts = pending.artifacts if isinstance(pending.artifacts, dict) else {}
            if isinstance(artifacts.get("cloud_fallback_approval"), dict) or isinstance(
                artifacts.get("provider_egress_approval"), dict
            ):
                job, response = handler.runtime.resolve_cloud_egress_approval(
                    parts[1],
                    confirmation_token=confirmation_token,
                )
                handler._json(200, {"job_id": job.job_id, "status": job.status, "response": response})
            else:
                job = handler.runtime.approve_job(parts[1], confirmation_token=confirmation_token)
                handler._json(200, {"job_id": job.job_id, "status": job.status})
        elif len(parts) == 3 and parts[0] == "approvals" and parts[2] == "reject":
            _drain_post_body(handler)
            job = handler.runtime.reject_approval(parts[1])
            handler._json(200, {"job_id": job.job_id, "status": job.status})
        elif len(parts) == 3 and parts[0] == "missions" and parts[2] == "cancel":
            _drain_post_body(handler)
            _cancel_mission(handler, parts[1])
        elif len(parts) == 3 and parts[0] == "missions" and parts[2] == "resume":
            _drain_post_body(handler)
            job = handler.runtime.resume_job(parts[1])
            handler._json(200, {"job_id": job.job_id, "status": job.status})
        elif len(parts) == 3 and parts[0] == "missions" and parts[2] == "decision":
            body = handler._read_body()
            choice = str(body.get("choice", body.get("answer", "")))[:MAX_FIELD_CHARS]
            job = handler.runtime.answer_user_decision(parts[1], choice)
            handler._json(200, {"job_id": job.job_id, "status": job.status})
        else:
            _drain_post_body(handler)
            handler._json(404, {"error": "not found"})
    except FileNotFoundError as exc:
        handler._json(404, {"error": str(exc)})
    except ValueError as exc:
        handler._json(400, {"error": str(exc)})


def _dispatch_tick_post(handler) -> None:
    """POST /tick: 200 + snapshot si el tick termina en el plazo; 202 + estado si sigue en curso."""
    _drain_post_body(handler)
    worker = getattr(handler, "tick_worker", None)
    if worker is None:
        handler._json(200, handler.runtime.tick().to_dict())
        return
    finished, snapshot = worker.request()
    if finished:
        handler._json(200, snapshot.to_dict())
        return
    handler._json(202, {"status": "tick_en_curso", "runtime": handler.runtime.get_status().to_dict()})
