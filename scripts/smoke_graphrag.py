from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexo.config import load_graph_config  # noqa: E402
from nexo.graphrag import (  # noqa: E402
    CommunitySummaryStore,
    GraphCommunityDetector,
    GraphRAGRetriever,
    summarize_graph_communities,
)
from scripts.smoke_graph import build_graph_for_workspace  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke manual de GraphRAG para Nexo.")
    parser.add_argument("--workspace", default=".", help="Workspace a indexar (default: cwd).")
    parser.add_argument("--backend", choices=["dict", "networkx"], default=None, help="Forzar backend.")
    parser.add_argument("--run-dream", action="store_true", help="Generar summaries como lo haria Dream.")
    parser.add_argument("--show-communities", action="store_true", help="Listar comunidades detectadas.")
    parser.add_argument("--global-search", default="", help="Buscar contra summaries persistidos/generados.")
    args = parser.parse_args(argv)

    graph = build_graph_for_workspace(Path(args.workspace).resolve(), args.backend)
    if graph is None:
        return 0

    config = dataclasses.replace(load_graph_config(), graphrag_enabled=True)
    summaries = CommunitySummaryStore.for_graph(graph).load_all()
    if args.run_dream or not summaries:
        summaries = summarize_graph_communities(graph, config=config)

    if args.show_communities:
        communities = GraphCommunityDetector().detect(graph)
        print(json.dumps({"community_count": len(communities), "sizes": [len(c) for c in communities[:20]]}, indent=2))

    if args.global_search:
        result = GraphRAGRetriever(graph, summaries, config=config).search(args.global_search, mode="global")
        print(json.dumps({"hits": [s.title for s in result.community_hits], "expanded_paths": result.expanded_paths}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
