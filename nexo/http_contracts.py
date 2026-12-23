from __future__ import annotations

from nexo.redaction import redact_sensitive_text

HTTP_CONTRACT_NAME = "nexo.local_http"
HTTP_CONTRACT_VERSION = "0.2.0"
GRAPH_CONTRACT_NAME = "nexo.graph"
GRAPH_CONTRACT_VERSION = "0.1.0"
HTTP_STABLE_ENDPOINTS: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/health", "domain": "health"},
    {"method": "GET", "path": "/capabilities", "domain": "health"},
    {"method": "GET", "path": "/workspace", "domain": "workspace"},
    {"method": "GET", "path": "/conversation", "domain": "conversation"},
    {"method": "GET", "path": "/diagnostics", "domain": "diagnostics"},
    {"method": "GET", "path": "/models", "domain": "models"},
    {"method": "GET", "path": "/models/status", "domain": "models"},
    {"method": "GET", "path": "/models/providers", "domain": "models"},
    {"method": "GET", "path": "/models/selection", "domain": "models"},
    {"method": "GET", "path": "/security/policy", "domain": "security"},
    {"method": "GET", "path": "/license/status", "domain": "license"},
    {"method": "GET", "path": "/license/activation", "domain": "license"},
    {"method": "GET", "path": "/plugins", "domain": "plugins"},
    {"method": "GET", "path": "/skills", "domain": "skills"},
    {"method": "GET", "path": "/extras", "domain": "extras"},
    {"method": "GET", "path": "/worktrees", "domain": "git"},
    {"method": "GET", "path": "/dashboard", "domain": "observability"},
    {"method": "GET", "path": "/console", "domain": "observability"},
    {"method": "GET", "path": "/dashboard/data", "domain": "observability"},
    {"method": "GET", "path": "/dashboard/observability", "domain": "observability"},
    {"method": "GET", "path": "/dashboard/run-tree", "domain": "observability"},
    {"method": "GET", "path": "/graph-status", "domain": "graph"},
    {"method": "GET", "path": "/graph/impact", "domain": "graph"},
    {"method": "GET", "path": "/graph/subgraph", "domain": "graph"},
    {"method": "GET", "path": "/jobs", "domain": "runtime"},
    {"method": "GET", "path": "/missions", "domain": "runtime"},
    {"method": "GET", "path": "/approvals", "domain": "approvals"},
    {"method": "GET", "path": "/events", "domain": "events"},
    {"method": "GET", "path": "/conflicts", "domain": "conflicts"},
    # Subrutas de mision consumidas por la extension VS Code (integrations_contract):
    {"method": "GET", "path": "/missions/<id>/timeline", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/report", "domain": "runtime"},
    {"method": "POST", "path": "/jobs", "domain": "runtime"},
    {"method": "POST", "path": "/missions", "domain": "runtime"},
    {"method": "POST", "path": "/workspace/open", "domain": "workspace"},
    {"method": "POST", "path": "/conversation/permission", "domain": "conversation"},
    {"method": "POST", "path": "/conversation/working-directories", "domain": "conversation"},
    {"method": "POST", "path": "/conversation/project", "domain": "conversation"},
    {"method": "POST", "path": "/searches/<id>/cancel", "domain": "tools"},
    {"method": "POST", "path": "/models/switch", "domain": "models"},
    {"method": "POST", "path": "/models/selection", "domain": "models"},
    {"method": "POST", "path": "/models/benchmark", "domain": "models"},
    {"method": "POST", "path": "/models/provider/<alias>/test", "domain": "models"},
    {"method": "POST", "path": "/security/policy/check", "domain": "security"},
    {"method": "POST", "path": "/license/import", "domain": "license"},
    {"method": "POST", "path": "/license/clear", "domain": "license"},
    {"method": "POST", "path": "/worktrees", "domain": "git"},
    {"method": "POST", "path": "/tools/<tool>/run", "domain": "tools"},
    {"method": "POST", "path": "/approvals/<id>/approve", "domain": "approvals"},
    {"method": "POST", "path": "/approvals/<id>/reject", "domain": "approvals"},
    {"method": "POST", "path": "/missions/<id>/cancel", "domain": "runtime"},
    {"method": "POST", "path": "/missions/<id>/resume", "domain": "runtime"},
    {"method": "POST", "path": "/missions/<id>/decision", "domain": "runtime"},
    {"method": "POST", "path": "/conflicts/<id>/resolve", "domain": "conflicts"},
    # Context items / attachments para el composer (GAP-NEXO-003).
    {"method": "GET", "path": "/context/capabilities", "domain": "context"},
    {"method": "GET", "path": "/context/items", "domain": "context"},
    {"method": "POST", "path": "/context/items", "domain": "context"},
    {"method": "POST", "path": "/context/items/<id>/delete", "domain": "context"},
)

# Rutas enrutadas internas/auxiliares (no parte del contrato estable para
# integraciones externas, pero declaradas para evitar drift silencioso ruta<->contrato).
HTTP_INTERNAL_ENDPOINTS: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/status", "domain": "runtime"},
    {"method": "GET", "path": "/metrics", "domain": "observability"},
    {"method": "GET", "path": "/dream/status", "domain": "observability"},
    {"method": "GET", "path": "/dream-status", "domain": "observability"},
    {"method": "GET", "path": "/web/audit", "domain": "tools"},
    {"method": "GET", "path": "/web-audit", "domain": "tools"},
    {"method": "GET", "path": "/conflicts/<id>", "domain": "conflicts"},
    {"method": "GET", "path": "/missions/<id>", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/events", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/artifacts", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/validation", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/conflicts", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/diff", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/checkpoints", "domain": "runtime"},
    {"method": "GET", "path": "/missions/<id>/checkpoints/<chk>/preview", "domain": "runtime"},
    {"method": "GET", "path": "/reports/<job>/<file>", "domain": "observability"},
    {"method": "POST", "path": "/tick", "domain": "runtime"},
)


def declared_route_templates() -> frozenset[tuple[str, str]]:
    """(method, path) de TODAS las rutas declaradas (estables + internas).

    Fuente de verdad unica para detectar drift: toda ruta realmente enrutada
    deberia aparecer aqui o marcarse explicitamente.
    """
    return frozenset(
        (str(entry["method"]), str(entry["path"])) for entry in (*HTTP_STABLE_ENDPOINTS, *HTTP_INTERNAL_ENDPOINTS)
    )


# NX-20: nombres publicos para los limites/util consumidos por otros modulos
# (credentials, doctor, http_server, http_handlers/*). La API estable es el
# nombre publico; los alias privados deprecados se eliminaron (cero consumidores).
MAX_BODY_BYTES = 65_536  # 64 KB — prevents OOM on oversized POST bodies
MAX_FIELD_CHARS = 2_048  # max length for kind/objective/input_query fields
RATE_LIMIT_WINDOW_SECONDS = 1.0
RATE_LIMIT_MAX_REQUESTS = 200


def _string_tuple(value: object) -> tuple[str, ...]:
    """Coerce a JSON body field into a tuple of clean strings.

    Accepts a list/tuple of scalars or a comma-separated string; anything
    else yields an empty tuple. Used for affected_paths and similar inputs.
    """
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    return ()


def redact_base_url(base_url: str) -> str:
    """Strip embedded credentials from a base_url before exposing it."""
    if not base_url:
        return ""
    redacted = redact_sensitive_text(base_url, 300)
    if "@" in redacted:
        scheme, _, rest = redacted.partition("://")
        host = rest.split("@", 1)[-1]
        return f"{scheme}://[REDACTED]@{host}" if scheme else f"[REDACTED]@{host}"
    return redacted


def _safe_job_dict(job_dict: dict) -> dict:
    """Return a copy of a job dict with sensitive content stripped.

    pending_patch may contain full file content — never expose it over HTTP.
    execution_trace can be very long — truncate to keep responses lean.
    """
    out = {k: v for k, v in job_dict.items() if k != "pending_patch"}
    if job_dict.get("pending_patch") is not None:
        out["pending_patch"] = {"redacted": True}
    trace = out.get("execution_trace")
    if isinstance(trace, list) and len(trace) > 20:
        out["execution_trace"] = trace[-20:]
    return out


def _safe_artifacts(artifacts: object) -> dict[str, object]:
    if not isinstance(artifacts, dict):
        return {}
    safe: dict[str, object] = {}
    for key, value in artifacts.items():
        if key in {"pending_patch", "proposed_patch"}:
            safe[key] = {"redacted": True}
            continue
        if "raw_response" in key:
            safe[key] = redact_sensitive_text(value, 600)
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe[key] = redact_sensitive_text(value, 1200) if isinstance(value, str) else value
        elif isinstance(value, dict):
            safe[key] = {
                str(k): _safe_nested(v)
                for k, v in list(value.items())[:20]
                if k not in {"pending_patch", "content", "source_excerpt"}
            }
        elif isinstance(value, list):
            safe[key] = [_safe_nested(item) for item in value[:20]]
        else:
            safe[key] = str(value)[:600]
    return safe


_TOOL_PATH_FIELDS = {
    "absolute_path",
    "cwd",
    "destination",
    "path",
    "paths",
    "root",
    "roots",
    "roots_examined",
    "source",
}
_TOOL_BLOCKED_FIELDS = {"content", "pending_patch", "proposed_patch", "raw_response", "source_excerpt"}


def _safe_tool_artifacts(artifacts: object) -> dict[str, object]:
    """Sanitiza artifacts efimeros conservando rutas locales exactas para la UI."""

    if not isinstance(artifacts, dict):
        return {}
    safe: dict[str, object] = {}
    for key, value in list(artifacts.items())[:40]:
        field = str(key).casefold()
        if field in {"pending_patch", "proposed_patch"}:
            safe[str(key)] = {"redacted": True}
        elif field not in _TOOL_BLOCKED_FIELDS:
            safe[str(key)] = _safe_tool_value(value, field=field)
    return safe


def _safe_tool_value(value: object, *, field: str = "") -> object:
    if isinstance(value, str):
        if field in _TOOL_PATH_FIELDS:
            return value[:4000]
        return redact_sensitive_text(value, 1200)
    if isinstance(value, dict):
        return {
            str(key): _safe_tool_value(item, field=str(key).casefold())
            for key, item in list(value.items())[:40]
            if str(key).casefold() not in _TOOL_BLOCKED_FIELDS
        }
    if isinstance(value, (list, tuple)):
        return [_safe_tool_value(item, field=field) for item in list(value)[:50]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_sensitive_text(str(value), 600)


def _mission_detail(job) -> dict[str, object]:
    payload = _safe_job_dict(job.to_dict())
    payload["artifacts"] = _safe_artifacts(payload.get("artifacts"))
    return payload


def _safe_conflict_payload(conflict: object) -> dict[str, object]:
    raw = conflict.to_dict() if hasattr(conflict, "to_dict") else conflict
    if not isinstance(raw, dict):
        return {}
    return _safe_nested(raw)


def _safe_nested(value: object) -> object:
    if isinstance(value, str):
        return redact_sensitive_text(value, 1200)
    if isinstance(value, dict):
        return {str(key): _safe_nested(item) for key, item in value.items() if str(key).lower() != "content"}
    if isinstance(value, list):
        return [_safe_nested(item) for item in value[:30]]
    return value


def _job_events(job) -> list[dict[str, object]]:
    return list(job.execution_trace[-50:])


def _validation_payload(job) -> dict[str, object]:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    return {
        "job_id": job.job_id,
        "status": job.status,
        "task_state": job.task_state or {},
        "completion_evaluation": _safe_artifacts(artifacts).get("completion_evaluation", {}),
        "validation_report": _safe_artifacts(artifacts).get("validation_report", {}),
        "post_patch_verification": _safe_artifacts(artifacts).get("post_patch_verification", {}),
    }
