"""Observabilidad historica: ``observability.get`` -> ``observability.snapshot`` (``observability_view``).

Solo lectura del data dir del proyecto de la conversacion, con las fuentes que ya escribe el
runtime: la cola de ``activity.log`` (rotado por ``ActivityLogger``), la auditoria persistida de
herramientas web (``web_audit.jsonl``), los metadatos persistidos de egreso a proveedores
(``provider_egress.jsonl``), los locks de workspace (sin ``lock_token``),
el historial de jobs y las metricas agregadas por modelo de ``MetricsCollector``. Todo texto va
redactado y acotado.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.provider_egress_journal import read_dispatches
from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore

MAX_LOG_LINES = 200
MAX_LOG_BYTES = 256 * 1024
MAX_ROWS = 50
_LOG_LINE = re.compile(r"^\[(?P<at>[^\]]{1,40})\] (?P<level>[A-Z]{2,10}): (?P<message>.*)$")


def _text(value: object, limit: int = 300) -> str:
    return redact_sensitive_text(str(value or ""), limit)


def _activity_log(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"available": False, "lines": [], "truncated": False}
    size = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(max(0, size - MAX_LOG_BYTES))
        raw = handle.read().decode("utf-8", errors="replace").splitlines()
    if size > MAX_LOG_BYTES and raw:
        raw = raw[1:]  # la primera linea puede estar cortada por el seek
    lines = []
    for line in raw[-MAX_LOG_LINES:]:
        match = _LOG_LINE.match(line)
        if match is None:
            continue
        lines.append({"at": match["at"], "level": match["level"], "message": _text(match["message"], 500)})
    lines.reverse()
    return {"available": True, "lines": lines, "truncated": size > MAX_LOG_BYTES or len(raw) > MAX_LOG_LINES}


def _web_egress(data_dir: Path) -> list[dict[str, Any]]:
    path = data_dir / "web_audit.jsonl"
    if not path.is_file():
        return []
    rows = JsonlStore(path).tail(MAX_ROWS)
    return [
        {
            "kind": "web",
            "at": _text(row.get("timestamp"), 40),
            "target": _text(row.get("url"), 300),
            "event": _text(row.get("tool"), 60),
            "detail": _text(row.get("purpose"), 300) or None,
        }
        for row in reversed(rows)
        if isinstance(row, dict)
    ]


def _provider_egress(engine: Any) -> list[dict[str, Any]]:
    port = getattr(getattr(engine, "model_caller", None), "egress_port", None)
    activities = getattr(port, "activities", None)
    if not callable(activities):
        return []
    activity_rows = activities()
    if not isinstance(activity_rows, Iterable):
        raise ValueError("El proveedor no devolvio un historial de egreso valido")
    return [
        {
            "kind": "provider",
            "at": None,
            "target": _text(item.provider, 120),
            "event": _text(item.event, 60),
            "detail": _text(item.detail, 300) or None,
        }
        for item in reversed(tuple(activity_rows)[-MAX_ROWS:])
    ]


def _locks(runtime: Any) -> list[dict[str, Any]]:
    manager = getattr(runtime, "workspace_locks", None)
    if manager is None:
        return []
    rows = []
    for lock in manager.list_locks()[:MAX_ROWS]:
        payload = lock.to_dict(include_token=False)
        rows.append(
            {
                "target": _text(payload.get("target"), 600),
                "owner_job_id": _text(payload.get("owner_job_id"), 80),
                "mode": _text(payload.get("mode"), 20),
                "state": _text(payload.get("state"), 40),
                "expires_at": _text(payload.get("expires_at"), 40) or None,
                "expired": bool(payload.get("expired")),
            }
        )
    return rows


def _runs(runtime: Any) -> list[dict[str, Any]]:
    try:
        jobs = sorted(runtime.list_jobs(), key=lambda job: job.updated_at, reverse=True)[:MAX_ROWS]
    except Exception:  # noqa: BLE001 - store corrupto: el resto del snapshot sigue
        return []
    rows = []
    for job in jobs:
        artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
        usage = artifacts.get("llm_usage") if isinstance(artifacts.get("llm_usage"), dict) else {}
        tokens = usage.get("estimated_tokens") if isinstance(usage, dict) else None
        rows.append(
            {
                "job_id": _text(job.job_id, 64),
                "kind": _text(job.kind, 60),
                "objective": _text(job.objective, 240),
                "status": _text(job.status, 40),
                "model": _text(artifacts.get("model_alias"), 120) or None,
                "tokens": tokens if type(tokens) is int and tokens >= 0 else None,
                "created_at": _text(job.created_at, 40),
                "updated_at": _text(job.updated_at, 40),
            }
        )
    return rows


def _metrics(data_dir: Path) -> dict[str, Any]:
    from nexo.metrics import MetricsCollector

    metrics = MetricsCollector(data_dir=data_dir).collect()
    return {
        "missions_total": metrics.missions_total,
        "missions_completed": metrics.missions_completed,
        "missions_failed": metrics.missions_failed,
        "missions_blocked": metrics.missions_blocked,
        "security_blocks": metrics.security_blocks,
        "estimated_tokens": metrics.estimated_tokens,
        "success_rate": round(metrics.success_rate, 4),
        "average_duration_seconds": round(metrics.average_duration_seconds, 3),
        "models": [
            {"model": _text(alias, 120), "jobs": int(count)}
            for alias, count in sorted(metrics.model_usage.items(), key=lambda item: (-item[1], item[0]))[:MAX_ROWS]
        ],
    }


def build_observability_snapshot(context: RequestContext) -> dict[str, Any]:
    engine = context.session().engine
    profile = engine.project_context.profile
    data_dir = Path(profile.data_dir)
    runtime = getattr(engine, "agent_runtime", None)
    return {
        "data_dir": _text(data_dir, 600),
        "activity_log": _activity_log(Path(profile.log_file)),
        "egress": read_dispatches(data_dir / "provider_egress.jsonl")
        + _provider_egress(engine)
        + _web_egress(data_dir),
        "provider_egress_scope": "persistent",
        "locks": _locks(runtime),
        "runs": _runs(runtime) if runtime is not None else [],
        "metrics": _metrics(data_dir),
    }


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def run() -> None:
        try:
            if set(request) - {"type", "id", "conversation_id"}:
                raise ValueError("Campos de observabilidad no admitidos")
            context.emit(
                {
                    "type": "observability.snapshot",
                    "id": context.request_id,
                    "conversation_id": context.conversation_id,
                    "observability": build_observability_snapshot(context),
                }
            )
        except Exception as exc:  # noqa: BLE001 - frontera de transporte, correlada y redactada
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(run)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.OBSERVABILITY_VIEW_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"observability_view": 1} if all(registry.get(name) is handle for name in handlers()) else {}
