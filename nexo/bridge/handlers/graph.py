"""Graph requests run off the reader, against the conversation's own engine."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import nexo.bridge.events as events
import nexo.bridge.protocol as protocol
from nexo.bridge.graph_answers import answer_for_engine
from nexo.bridge.graph_service import snapshot_for_engine
from nexo.bridge.handlers import RequestContext, RequestHandler
from nexo.http_handlers.graph_payloads import graph_impact_payload, graph_subgraph_payload


def _text(request: Mapping[str, Any], field: str) -> str:
    value = request.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise ValueError(f"{field} debe ser texto no vacio de hasta 2000 caracteres")
    return value.strip()


def handle(context: RequestContext, request: Mapping[str, Any]) -> None:
    def execute() -> None:
        def emit(kind: str, **payload: object) -> None:
            context.emit(
                {"type": kind, "id": context.request_id, "conversation_id": context.conversation_id, **payload}
            )

        try:
            engine = context.session().engine
            graph = getattr(engine, "code_graph", None)
            if graph is not None:
                root = engine.project_context.profile.root_path.resolve()
                primary = context.scope().primary_working_directory
                if graph.workspace_root != root or (primary is not None and primary.resolve() != root):
                    raise ValueError("El grafo no pertenece al proyecto activo de la conversacion")
            cap = request.get("max_nodes", 2000)
            if type(cap) is not int or not 1 <= cap <= 2000:
                raise ValueError("max_nodes debe ser un entero entre 1 y 2000")
            if context.request_type == "graph.rebuild":
                if context.session().is_busy():
                    context.emit(events.busy(context.request_id, context.conversation_id))
                    return
                if graph is None:
                    raise ValueError("Grafo no configurado en este proyecto")
                emit("graph.progress", phase="started")
                engine.inventory.refresh()
                graph.build_from_inventory(engine.inventory)
                emit("graph.progress", phase="completed")
            if context.request_type in {"graph.get", "graph.rebuild"}:
                emit("graph.snapshot", snapshot=snapshot_for_engine(engine, max_nodes=cap))
            elif context.request_type == "graph.impact":
                paths = request.get("paths")
                if (
                    not isinstance(paths, list)
                    or not 1 <= len(paths) <= 20
                    or not all(isinstance(path, str) and 0 < len(path) <= 2000 for path in paths)
                ):
                    raise ValueError("paths debe contener de 1 a 20 rutas validas")
                emit("graph.impact.result", impact=graph_impact_payload(graph, paths))
            elif context.request_type == "graph.subgraph":
                emit(
                    "graph.subgraph.result",
                    subgraph=graph_subgraph_payload(graph, _text(request, "root"), max_nodes=min(cap, 50)),
                )
            elif context.request_type == "graph.ask":
                emit(
                    "graph.answer",
                    answer=answer_for_engine(
                        engine,
                        _text(request, "question"),
                        selected_id=_text(request, "selected_id") if "selected_id" in request else None,
                    ),
                )
        except Exception as exc:  # noqa: BLE001 - transport boundary, correlated and redacted
            context.emit(
                events.error(
                    f"{context.request_type}: {type(exc).__name__}: {exc}",
                    conversation_id=context.conversation_id,
                    request_id=context.request_id,
                )
            )

    context.defer(execute)


def handlers() -> dict[str, RequestHandler]:
    return dict.fromkeys(protocol.GRAPH_REQUEST_TYPES, handle)


def features(registry: Mapping[str, RequestHandler]) -> dict[str, int]:
    return {"code_graph": 1} if all(registry.get(name) is handle for name in handlers()) else {}
