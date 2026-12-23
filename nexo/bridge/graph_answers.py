"""Grounded structural answers; never invokes a model or an execution tool."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any

from nexo.code_graph import module_node_id
from nexo.code_graph_contracts import GraphNode, NodeKind
from nexo.graphrag import CommunitySummaryStore, GraphRAGRetriever
from nexo.http_handlers.graph_payloads import safe_graph_identifier
from nexo.redaction import redact_known_secrets, redact_sensitive_text

_PATH_QUESTION = re.compile(r"\b(?:de|from)\s+([^\s,?¿]+)\s+(?:a|to|hasta)\s+([^\s,?¿]+)", re.IGNORECASE)
_ID_CAP = 128

# Intenciones estructurales sobre un nodo ya identificado. Se evaluan sobre el texto sin acentos ni mayusculas.
# Importa el SENTIDO: "que importa X" son las dependencias salientes de X; "quien importa/depende de X" son sus
# dependientes (el impacto de cambiarlo). Antes ambas devolvian el impacto (dependientes), que es lo contrario.
_FORWARD_INTENT = re.compile(
    r"\bque\s+(?:importa|importan|usa|utiliza|llama|requiere|necesita)\b"
    r"|\bde\s+que\s+depende\b|\bdependencias?\s+de\b|\bwhat\s+does\b.+\b(?:import|use|call|depend\s+on)\b"
    r"|\b(?:imports?|dependencies)\s+of\b|\bdepends?\s+on\s+what\b"
)
_TESTS_INTENT = re.compile(
    r"\b(?:tests?|pruebas)\s+(?:de|del|para|for|of)\b|\bque\s+(?:tests?|pruebas)\b|\btests?\s+cubr"
)
_HUBS_INTENT = re.compile(
    r"\bmas\s+conectad|\bmost\s+connected\b|\bhubs?\b|\bmas\s+(?:central|importante)|\bnucleo\b|\bcore\s+modules?\b"
)
_HUBS_LIMIT = 5
_LIST_PREVIEW = 20


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def _answer(kind: str, text: str, *, ids=(), values=None, truncated=False, sections=None) -> dict[str, object]:
    picked = list(dict.fromkeys(ids))
    return {
        "kind": kind,
        "text": redact_known_secrets(text, 5000),
        "nodeIds": [safe_graph_identifier(item, 300) for item in picked[:_ID_CAP]],
        "values": values or {},
        "source": "runtime",
        "usesModel": False,
        "truncated": bool(truncated) or len(picked) > _ID_CAP or len(text) > 5000,
        "sections": sections or [],
    }


def _contains(query: str, value: str) -> bool:
    offset = query.find(value)
    while offset >= 0:
        before = query[offset - 1] if offset else " "
        after = query[offset + len(value)] if offset + len(value) < len(query) else " "
        if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
            return True
        offset = query.find(value, offset + 1)
    return False


def _matches(graph: Any, nodes: tuple[GraphNode, ...], question: str) -> list[GraphNode]:
    token = question.strip(" `\"'.,;:!?").casefold()
    exact = graph.get_node(question.strip(" `\"'.,;:!?"))
    if exact is not None:
        return [exact]
    ranked = []
    for node in nodes:
        score = 0
        for weight, raw in enumerate((PurePosixPath(node.path).stem, node.name, node.path, node.id), 1):
            value = raw.casefold()
            if value == token:
                score = max(score, 100 + weight)
            elif len(value) >= 2 and _contains(token, value):
                score = max(score, 10 + weight)
        if score:
            ranked.append((score + (node.kind is NodeKind.MODULE), node))
    ranked.sort(key=lambda item: (-item[0], item[1].id))
    return [node for score, node in ranked if score == ranked[0][0]][:8] if ranked else []


def answer_for_engine(engine: Any, question: str, *, selected_id: str | None = None) -> dict[str, object]:
    graph = getattr(engine, "code_graph", None)
    if graph is None or not getattr(graph.config, "enabled", True) or not graph.is_ready():
        return _answer("unavailable", "El grafo no esta disponible para esta consulta.")
    # Las respuestas estructurales no usan comunidades: no se paga su calculo en cada pregunta.
    nodes, _edges, stats, cut = graph.export_snapshot(include_communities=False)
    if stats.get("build_aborted"):
        return _answer("unavailable", "La construccion del grafo no termino.")
    partial = bool(stats.get("truncated"))
    path_question = _PATH_QUESTION.search(question)
    if path_question:
        endpoints = [_matches(graph, nodes, token) for token in path_question.groups()]
        if any(len(hits) != 1 for hits in endpoints):
            return _answer(
                "node_missing", "Indica rutas o simbolos unicos para ambos extremos.", truncated=partial or cut
            )
        start, end = (hits[0] for hits in endpoints)
        path, limited = graph.dependency_path(start.id, end.id)
        path_values = {"from": safe_graph_identifier(start.id, 300), "to": safe_graph_identifier(end.id, 300)}
        if path is None:
            return _answer(
                "path_missing",
                "No se encontro un camino en el grafo consultado.",
                values=path_values,
                truncated=limited,
            )
        path_values["steps"] = " -> ".join(safe_graph_identifier(item, 300) for item in path[:_ID_CAP])
        return _answer("path_found", "Camino: " + path_values["steps"], ids=path, values=path_values, truncated=limited)
    folded = _fold(question)
    matches = _matches(graph, nodes, question)
    if not matches and _HUBS_INTENT.search(folded):
        top = graph.top_connected(_HUBS_LIMIT)
        if not top:
            return _answer(
                "node_missing", "No hay relaciones entre archivos en el grafo consultado.", truncated=partial or cut
            )
        listing = ", ".join(f"{safe_graph_identifier(node.path, 300)} ({count})" for node, count in top)
        return _answer(
            "hubs",
            f"Modulos mas conectados (relaciones con otros archivos): {listing}.",
            ids=[node.id for node, _count in top],
            values={"count": len(top), "list": listing},
            truncated=partial,
        )
    if not matches and selected_id is not None:
        selected = graph.get_node(selected_id)
        if selected is None:
            return _answer("node_missing", "El nodo seleccionado ya no pertenece al grafo actual.")
        matches = [selected]
    if len(matches) == 1 and _FORWARD_INTENT.search(folded):
        node = matches[0]
        dependencies = graph.get_dependencies([node.path], depth=1)
        listed = ", ".join(safe_graph_identifier(path, 300) for path in dependencies[:_LIST_PREVIEW])
        more = f" y {len(dependencies) - _LIST_PREVIEW} mas" if len(dependencies) > _LIST_PREVIEW else ""
        text = (
            f"{safe_graph_identifier(node.path, 300)} depende de {len(dependencies)} archivos: {listed}{more}."
            if dependencies
            else f"{safe_graph_identifier(node.path, 300)} no depende de otros archivos del grafo."
        )
        return _answer(
            "dependencies",
            text,
            ids=[node.id, *(module_node_id(path) for path in dependencies)],
            values={
                "path": safe_graph_identifier(node.path, 300),
                "dependencies": len(dependencies),
                "list": listed + more,
            },
            truncated=partial or len(dependencies) > _ID_CAP,
        )
    if len(matches) == 1 and _TESTS_INTENT.search(folded):
        inspected = graph.node_impact(matches[0].id)
        if inspected is None:
            return _answer("node_missing", "El nodo ya no esta disponible para calcular tests.")
        node, report = inspected
        tests = list(report.affected_tests)
        listed = ", ".join(safe_graph_identifier(path, 300) for path in tests[:_LIST_PREVIEW])
        text = (
            f"Tests que cubren {safe_graph_identifier(node.path, 300)}: {len(tests)}: {listed}."
            if tests
            else f"{safe_graph_identifier(node.path, 300)} no tiene tests asociados en el grafo."
        )
        return _answer(
            "tests",
            text,
            ids=[node.id, *(module_node_id(path) for path in tests)],
            values={"path": safe_graph_identifier(node.path, 300), "tests": len(tests), "list": listed},
            truncated=bool(report.truncated) or len(tests) > _ID_CAP,
        )
    if len(matches) == 1:
        inspected = graph.node_impact(matches[0].id)
        if inspected is None:
            return _answer("node_missing", "El nodo ya no esta disponible para calcular impacto.")
        node, report = inspected
        impact_values = {
            "path": safe_graph_identifier(node.path, 300),
            "dependents": len(report.direct_dependents),
            "risk": len(report.transitive_risk),
            "tests": len(report.affected_tests),
        }
        ids = [node.id, *report.direct_dependents, *report.affected_tests]
        return _answer(
            "impact",
            f"Impacto de {impact_values['path']}: {impact_values['dependents']} dependientes y {impact_values['tests']} tests.",
            ids=ids,
            values=impact_values,
            truncated=report.truncated,
        )
    if matches:
        return _answer(
            "matches",
            "Hay varios simbolos coincidentes; selecciona uno.",
            ids=[node.id for node in matches],
            truncated=partial or cut,
        )
    # Reuse existing GraphRAG summaries, filtering stale members before retrieval.
    if not graph.config.graphrag_enabled:
        return _answer("node_missing", "Indica una ruta o selecciona un nodo.", truncated=partial or cut)
    known_paths, known_ids = {node.path for node in nodes}, {node.id for node in nodes}
    try:
        summaries = [
            replace(
                summary,
                member_paths=[path for path in summary.member_paths if path in known_paths],
                member_node_ids=[item for item in summary.member_node_ids if item in known_ids],
            )
            for summary in CommunitySummaryStore.for_graph(graph).load_all()
            if any(path in known_paths for path in summary.member_paths)
        ]
        result = GraphRAGRetriever(graph, summaries).search(question, mode="global", limit=3)
    except Exception:  # noqa: BLE001 - optional retrieval degrades to structural search
        result = None
    if result is not None and result.community_hits:
        sections = [
            {"title": redact_sensitive_text(item.title, 160), "summary": redact_sensitive_text(item.summary, 600)}
            for item in result.community_hits
        ]
        ids = [node_id for item in result.community_hits for node_id in item.member_node_ids]
        return _answer(
            "retrieval",
            "\n".join(f"{item['title']}: {item['summary']}" for item in sections),
            ids=ids,
            sections=sections,
            truncated=partial or cut,
        )
    return _answer(
        "node_missing",
        "No hay evidencia para responder. Indica una ruta o selecciona un nodo.",
        truncated=partial or cut,
    )
