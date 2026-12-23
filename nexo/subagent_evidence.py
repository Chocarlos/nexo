"""Pizarra de evidencia compartida padre -> subagentes (pjm #0220).

Cuando se despachan varios subagentes en paralelo, cada uno arrancaba a ciegas
y volvian a leer los mismos archivos base del padre. Esta ficha compacta
(rutas ya leidas segun el ``ToolEvidenceLedger`` del padre + firmas de
simbolos segun ``code_graph``, sin cuerpos) se inyecta en el prompt de cada
subagente ANTES del mini-loop para que vaya directo al grano.

Pura y best-effort: sin records no hay ficha; grafo no listo -> solo rutas.
"""

from __future__ import annotations

from typing import Any

from nexo.code_graph_contracts import NodeKind
from nexo.jobs import utc_now
from nexo.redaction import redact_sensitive_text

BRIEF_MAX_CHARS = 600
_BRIEF_MAX_PATHS = 8
_BRIEF_SIGNABLE_PATHS = 3
_SIGNABLE_KINDS = {NodeKind.FUNCTION, NodeKind.CLASS, NodeKind.METHOD}
_SIGNATURES_PER_PATH = 4


def render_path_signature(graph, path: str, *, max_symbols: int = _SIGNATURES_PER_PATH) -> str:
    """Firma compacta de un archivo: ``ruta: foo:12 function, Bar:30 class``.

    Sin grafo, grafo no listo o sin simbolos parseables devuelve solo ``ruta``
    (la ruta candidata sigue siendo util). Best-effort: nunca lanza. La usa
    tambien el lean prepass del turno (#0223) para el indice de rutas.
    """
    symbols = _path_symbols(graph, path, max_symbols)
    return f"{path}: {symbols}" if symbols else path


def build_shared_evidence_brief(records, graph=None, *, max_chars: int = BRIEF_MAX_CHARS) -> str:
    """Ficha <= max_chars con las rutas leidas por el padre y sus simbolos clave.

    ``records`` se asume en orden reciente-primero (el que devuelve
    ``ToolEvidenceLedger.recent``). Solo cuentan records ``ok`` con
    ``affected_path``; las firmas salen de ``nodes_in_path`` (name:line kind,
    sin cuerpos) para como maximo ``_BRIEF_SIGNABLE_PATHS`` rutas.
    """
    paths: list[str] = []
    chars_by_path: dict[str, int] = {}
    for record in records or ():
        path = str(getattr(record, "affected_path", "") or "")
        if not path or not getattr(record, "ok", False):
            continue
        if path not in chars_by_path:
            paths.append(path)
            try:
                chars_by_path[path] = int(getattr(record, "chars_read", 0) or 0)
            except (TypeError, ValueError):
                chars_by_path[path] = 0
    if not paths:
        return ""
    rendered_paths = []
    for path in paths[:_BRIEF_MAX_PATHS]:
        chars = chars_by_path[path]
        rendered_paths.append(f"{path} ({chars} chars)" if chars > 0 else path)
    lines = [
        "Ya leido por el padre (no re-leer salvo que necesites cuerpo completo): " + "; ".join(rendered_paths) + "."
    ]
    signatures = _path_signatures(graph, paths[:_BRIEF_SIGNABLE_PATHS])
    if signatures:
        lines.append("Simbolos: " + " | ".join(signatures))
    brief = "\n".join(lines)
    if len(brief) > max_chars:
        brief = brief[:max_chars] + "\n[...]"
    return brief


def _path_symbols(graph, path: str, max_symbols: int) -> str:
    if graph is None or not callable(getattr(graph, "is_ready", None)) or not graph.is_ready():
        return ""
    try:
        nodes = graph.nodes_in_path(path)
    except Exception:  # noqa: BLE001 - la firma nunca rompe al caller
        return ""
    symbols = [node for node in nodes if node.kind in _SIGNABLE_KINDS and getattr(node, "lineno", None)]
    if not symbols:
        return ""
    return ", ".join(f"{node.name}:{node.lineno} {node.kind.value}" for node in symbols[:max_symbols])


def _path_signatures(graph, paths: list[str]) -> list[str]:
    """Lineas ``ruta: simbolos`` para la pizarra; rutas sin simbolos se omiten."""
    if graph is None or not callable(getattr(graph, "is_ready", None)) or not graph.is_ready():
        return []
    rendered: list[str] = []
    for path in paths:
        try:
            nodes = graph.nodes_in_path(path)
        except Exception:  # noqa: BLE001 - la ficha nunca bloquea al subagente
            continue
        symbols = [node for node in nodes if node.kind in _SIGNABLE_KINDS and getattr(node, "lineno", None)]
        if not symbols:
            continue
        head = ", ".join(f"{node.name}:{node.lineno} {node.kind.value}" for node in symbols[:_SIGNATURES_PER_PATH])
        rendered.append(f"{path}: {head}")
    return rendered


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value]


def build_delegation_audit_record(
    *,
    parent_id: str,
    mission_mode: str,
    permission_mode: str,
    tasks: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    results: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    budget_snapshot: dict[str, Any] | None = None,
    approval_outcomes: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    conflicts: tuple[str, ...] | list[str] = (),
    integrated_paths: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Registro auditable y redactado de una orquestacion padre -> subagentes (T3.4 punto 8)."""
    sanitized_tasks = [
        {
            "task_id": str(item.get("task_id", "")),
            "role": str(item.get("role", "")),
            "objective": redact_sensitive_text(str(item.get("objective", "")), 400),
            "allowed_tools": _string_list(item.get("allowed_tools")),
            "read_only": bool(item.get("is_explorer", True)),
        }
        for item in tasks
        if isinstance(item, dict)
    ]
    sanitized_results = [
        {
            "task_id": str(item.get("task_id", "")),
            "role": str(item.get("role", "")),
            "status": str(item.get("status", "")),
            "tools_used": _string_list(item.get("tools_used")),
            "tokens_used": _safe_int(item.get("tokens_used")),
            "duration_ms": _safe_int(item.get("duration_ms")),
            "blocked_reason": redact_sensitive_text(str(item.get("blocked_reason", "")), 300),
            "has_proposed_patch": item.get("proposed_patch") is not None or item.get("staged_proposal") is not None,
        }
        for item in results
        if isinstance(item, dict)
    ]
    return {
        "recorded_at": utc_now(),
        "parent_id": redact_sensitive_text(parent_id, 128),
        "mission_mode": str(mission_mode),
        "permission_mode": str(permission_mode),
        "tasks": sanitized_tasks,
        "results": sanitized_results,
        "budget": dict(budget_snapshot or {}),
        "approvals": list(approval_outcomes),
        "conflicts": [redact_sensitive_text(str(c), 300) for c in conflicts],
        "integrated_paths": [str(p) for p in integrated_paths],
    }
