from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexo.code_graph import CodeKnowledgeGraph, build_code_graph  # noqa: E402
from nexo.config import Settings, load_graph_config  # noqa: E402
from nexo.inventory import ProjectInventory  # noqa: E402
from nexo.project_context import ProjectContextManager  # noqa: E402


def _node_payload(node: Any) -> dict[str, object]:
    data = dataclasses.asdict(node)
    kind = data.get("kind")
    if hasattr(kind, "value"):
        data["kind"] = kind.value
    return data


def _edge_payload(edge: Any) -> dict[str, object]:
    data = dataclasses.asdict(edge)
    kind = data.get("kind")
    if hasattr(kind, "value"):
        data["kind"] = kind.value
    return data


def _impact_payload(report: Any) -> dict[str, object]:
    data = dataclasses.asdict(report)
    risk_level = data.get("risk_level")
    if hasattr(risk_level, "value"):
        data["risk_level"] = risk_level.value
    return data


def build_graph_for_workspace(workspace: Path, backend: str | None) -> CodeKnowledgeGraph | None:
    """Construye un grafo real sobre un workspace usando el inventario como verdad."""
    settings = Settings()
    project_context = ProjectContextManager.from_project_path(
        workspace, settings.data_dir_name, max_scan_depth=settings.max_scan_depth
    )
    inventory = ProjectInventory(
        project_context=project_context,
        index_file=project_context.profile.index_file,
        max_file_chars=settings.max_index_file_chars,
    )
    inventory.refresh()
    config = load_graph_config()
    if backend:
        config = dataclasses.replace(config, backend_pref=backend)
    graph = build_code_graph(config, inventory)
    if graph is None:
        print("Graph layer deshabilitado (NEXO_GRAPH_ENABLED=0).")
        return None
    graph.build_from_inventory()
    return graph


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke manual del graph layer de Nexo.")
    parser.add_argument("--workspace", default=".", help="Workspace a indexar (default: cwd).")
    parser.add_argument("--backend", choices=["dict", "networkx"], default=None, help="Forzar backend.")
    parser.add_argument("--build", action="store_true", help="Construir el grafo desde el inventario.")
    parser.add_argument("--stats", action="store_true", help="Imprimir estadisticas del grafo.")
    parser.add_argument("--save", action="store_true", help="Persistir graph.json tras construir.")
    parser.add_argument("--depth", type=int, default=2, help="Profundidad para --dependents (default: 2).")
    parser.add_argument("--dependents", default="", help="Listar archivos que dependen del path indicado.")
    parser.add_argument("--impact", nargs="+", default=None, help="Calcular ImpactReport para uno o mas paths.")
    parser.add_argument("--subgraph", default="", help="Exportar subgrafo acotado alrededor de un path o node id.")
    parser.add_argument("--max-nodes", type=int, default=None, help="Tope de nodos para --subgraph.")
    parser.add_argument("--update", nargs="+", default=None, help="Reconstruir incrementalmente uno o mas paths.")
    args = parser.parse_args(argv)

    graph = build_graph_for_workspace(Path(args.workspace).resolve(), args.backend)
    if graph is None:
        return 0

    if args.save:
        target = graph.save()
        print(f"graph.json -> {target}")

    if args.stats or args.build:
        print(json.dumps(graph.stats(), indent=2, ensure_ascii=False))
    if args.dependents:
        payload = {
            "path": args.dependents,
            "depth": args.depth,
            "dependents": graph.get_dependents([args.dependents], depth=args.depth),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    if args.impact is not None:
        print(json.dumps(_impact_payload(graph.impact_surface(args.impact)), indent=2, ensure_ascii=False))
    if args.subgraph:
        nodes, edges = graph.export_subgraph(args.subgraph, max_nodes=args.max_nodes)
        payload = {
            "root": args.subgraph,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "nodes": [_node_payload(node) for node in nodes],
            "edges": [_edge_payload(edge) for edge in edges],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    if args.update is not None:
        graph.update_files(args.update)
        payload = {"updated": args.update, "stats": graph.stats()}
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
