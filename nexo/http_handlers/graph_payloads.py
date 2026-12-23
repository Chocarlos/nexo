from __future__ import annotations

import re
from typing import Any, cast

from nexo.http_contracts import GRAPH_CONTRACT_NAME, GRAPH_CONTRACT_VERSION, MAX_FIELD_CHARS
from nexo.redaction import redact_known_secrets, redact_sensitive_text


def graph_status_payload(graph: object | None) -> dict[str, object]:
    payload: dict[str, object] = {
        "graph_contract_name": GRAPH_CONTRACT_NAME,
        "graph_contract_version": GRAPH_CONTRACT_VERSION,
        "available": graph is not None,
        "fallback": "BFS/risk_policy/retrieval_default",
    }
    if graph is None:
        payload.update({"ready": False, "reason": "graph_not_configured"})
        return payload
    try:
        stats_fn = getattr(graph, "stats", None)
        if not callable(stats_fn):
            raise AttributeError("stats")
        stats = stats_fn()
    except Exception as exc:  # noqa: BLE001 - estado HTTP del grafo nunca rompe la API
        payload.update({"ready": False, "reason": "graph_status_error", "error": redact_sensitive_text(str(exc), 300)})
        return payload
    if not isinstance(stats, dict):
        payload.update({"ready": False, "reason": "graph_status_invalid"})
        return payload
    payload.update(safe_graph_stats(stats))
    payload["communities_available"] = graph_communities_available(graph)
    return payload


def graph_impact_payload(graph: object | None, paths: list[str]) -> dict[str, object]:
    safe_paths = safe_path_list(paths, cap=20)
    payload: dict[str, object] = {
        "graph_contract_name": GRAPH_CONTRACT_NAME,
        "graph_contract_version": GRAPH_CONTRACT_VERSION,
        "paths": safe_paths,
        "available": graph is not None,
        "fallback": "risk_policy",
    }
    if graph is None:
        payload.update({"ready": False, "impact": None, "reason": "graph_not_configured"})
        return payload
    try:
        is_ready = getattr(graph, "is_ready", None)
        ready = bool(is_ready()) and not bool(getattr(graph, "truncated", False)) if callable(is_ready) else False
    except Exception:
        ready = False
    if not ready:
        payload.update({"ready": False, "impact": None, "reason": "graph_not_ready"})
        return payload
    try:
        impact_surface = getattr(graph, "impact_surface", None)
        if not callable(impact_surface):
            raise AttributeError("impact_surface")
        report = impact_surface(safe_paths)
    except Exception as exc:  # noqa: BLE001
        payload.update(
            {
                "ready": False,
                "impact": None,
                "reason": "impact_error",
                "error": redact_sensitive_text(str(exc), 300),
            }
        )
        return payload
    payload.update({"ready": True, "impact": safe_impact_report(report)})
    return payload


def graph_subgraph_payload(graph: object | None, root: str, *, max_nodes: int | None = None) -> dict[str, object]:
    safe_root = redact_sensitive_text(str(root), MAX_FIELD_CHARS)
    payload: dict[str, object] = {
        "graph_contract_name": GRAPH_CONTRACT_NAME,
        "graph_contract_version": GRAPH_CONTRACT_VERSION,
        "root": safe_root,
        "available": graph is not None,
        "fallback": "no_subgraph",
    }
    if graph is None:
        payload.update({"ready": False, "nodes": [], "edges": [], "reason": "graph_not_configured"})
        return payload
    try:
        is_ready = getattr(graph, "is_ready", None)
        ready = bool(is_ready()) and not bool(getattr(graph, "truncated", False)) if callable(is_ready) else False
    except Exception:
        ready = False
    if not ready:
        payload.update({"ready": False, "nodes": [], "edges": [], "reason": "graph_not_ready"})
        return payload
    cap = max(1, min(int(max_nodes or getattr(getattr(graph, "config", None), "subgraph_export_cap", 50)), 50))
    try:
        export_subgraph = getattr(graph, "export_subgraph", None)
        if not callable(export_subgraph):
            raise AttributeError("export_subgraph")
        # One extra node proves whether the bounded result omits a neighbor.
        exported = export_subgraph(safe_root, max_nodes=cap + 1)
        nodes, edges = cast(Any, exported)
    except Exception as exc:  # noqa: BLE001
        payload.update(
            {
                "ready": False,
                "nodes": [],
                "edges": [],
                "reason": "subgraph_error",
                "error": redact_sensitive_text(str(exc), 300),
            }
        )
        return payload
    selected_nodes = list(nodes)[:cap]
    selected_ids = {node.id for node in selected_nodes}
    selected_edges = [edge for edge in edges if edge.src in selected_ids and edge.dst in selected_ids]
    payload.update(
        {
            "ready": True,
            "max_nodes": cap,
            "nodes": [safe_graph_node(node) for node in selected_nodes],
            "edges": [safe_graph_edge(edge) for edge in selected_edges[: cap * 2]],
            "truncated": len(nodes) > cap or len(selected_edges) > cap * 2,
        }
    )
    return payload


def safe_graph_stats(stats: dict[str, object]) -> dict[str, object]:
    edges_by_kind = stats.get("edges_by_kind")
    return {
        "backend": redact_sensitive_text(str(stats.get("backend", "") or ""), 120),
        "backend_reason": redact_sensitive_text(str(stats.get("backend_reason", "") or ""), 300),
        "ready": bool(stats.get("ready", False)),
        "node_count": safe_int(stats.get("node_count")),
        "edge_count": safe_int(stats.get("edge_count")),
        "edges_by_kind": {redact_sensitive_text(str(k), 80): safe_int(v) for k, v in edges_by_kind.items()}
        if isinstance(edges_by_kind, dict)
        else {},
        "truncated": bool(stats.get("truncated", False)),
        "build_aborted": bool(stats.get("build_aborted", False)),
        "building": bool(stats.get("building", False)),
        "built_at": redact_sensitive_text(str(stats.get("built_at", "") or ""), 80),
        "files_tracked": safe_int(stats.get("files_tracked")),
    }


def graph_communities_available(graph: object) -> bool:
    supported = getattr(graph, "communities_supported", None)
    if callable(supported):
        try:
            return bool(supported())
        except Exception:
            return False
    backend = getattr(graph, "backend", None)
    communities = getattr(backend, "communities", None)
    if not callable(communities):
        return False
    try:
        communities()
    except NotImplementedError:
        return False
    except Exception:
        return False
    return True


def safe_impact_report(report: object) -> dict[str, object]:
    risk_level = getattr(getattr(report, "risk_level", ""), "value", getattr(report, "risk_level", ""))
    return {
        "changed_paths": safe_path_list(getattr(report, "changed_paths", []), cap=20),
        "direct_dependents": safe_path_list(getattr(report, "direct_dependents", []), cap=20),
        "direct_dependents_count": len(getattr(report, "direct_dependents", []) or []),
        "transitive_risk": safe_path_list(getattr(report, "transitive_risk", []), cap=20),
        "transitive_risk_count": len(getattr(report, "transitive_risk", []) or []),
        "affected_tests": safe_path_list(getattr(report, "affected_tests", []), cap=20),
        "affected_tests_count": len(getattr(report, "affected_tests", []) or []),
        "risk_level": redact_sensitive_text(str(risk_level), 80),
        "recommendation": redact_sensitive_text(str(getattr(report, "recommendation", "") or ""), 600),
        "truncated": bool(getattr(report, "truncated", False)),
    }


_IDENTIFIER_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f<>\"'`|*?\\]")


def safe_graph_identifier(value: object, limit: int = 300) -> str:
    """Id, ruta o nombre de nodo: son claves de busqueda y se conservan tal cual.

    ``redact_sensitive_text`` convertia en ``[REDACTED_TOKEN]`` cualquier nombre de archivo largo (28 ids duplicados
    en este repositorio, y el renderer rechaza el grafo entero ante un id repetido). Se siguen redactando los
    secretos reconocibles; lo que no es una ruta ordinaria (caracteres de control o especiales, o demasiado largo)
    pasa por la redaccion completa.
    """
    text = str(value or "")
    if len(text) > limit or _IDENTIFIER_FORBIDDEN.search(text):
        return redact_sensitive_text(text, limit)
    return redact_known_secrets(text)


def safe_graph_node(node: object) -> dict[str, object]:
    kind = getattr(getattr(node, "kind", ""), "value", getattr(node, "kind", ""))
    return {
        "id": safe_graph_identifier(getattr(node, "id", ""), 300),
        "kind": redact_sensitive_text(str(kind), 80),
        "path": safe_graph_identifier(getattr(node, "path", ""), 300),
        "name": safe_graph_identifier(getattr(node, "name", ""), 160),
        "lineno": safe_int(getattr(node, "lineno", None)),
        "risk_score": safe_float(getattr(node, "risk_score", 0.0)),
    }


def safe_graph_edge(edge: object) -> dict[str, object]:
    kind = getattr(getattr(edge, "kind", ""), "value", getattr(edge, "kind", ""))
    return {
        "src": safe_graph_identifier(getattr(edge, "src", ""), 300),
        "dst": safe_graph_identifier(getattr(edge, "dst", ""), 300),
        "kind": redact_sensitive_text(str(kind), 80),
        "confidence": safe_float(getattr(edge, "confidence", 0.0)),
    }


def safe_path_list(items: object, *, cap: int) -> list[str]:
    if not isinstance(items, (list, tuple, set)):
        return []
    return [safe_graph_identifier(item, 300) for item in list(items)[:cap]]


def safe_int(value: object) -> int:
    try:
        if isinstance(value, int | float | str):
            return int(value or 0)
        return 0
    except (TypeError, ValueError):
        return 0


def safe_float(value: object) -> float:
    try:
        if isinstance(value, int | float | str):
            return float(value or 0.0)
        return 0.0
    except (TypeError, ValueError):
        return 0.0
