"""Read-only graph projection shared by the Desktop bridge handlers.

The graph owns its synchronization. No source contents or model calls cross this
boundary; impact and subgraphs reuse the existing HTTP domain projections.
"""

from __future__ import annotations

import hashlib
from typing import Any

from nexo.graph_file_metadata import CEILING_SOURCE, integer_metadata
from nexo.http_handlers.graph_payloads import (
    graph_status_payload,
    safe_float,
    safe_graph_edge,
    safe_graph_node,
    safe_graph_stats,
)
from nexo.redaction import redact_sensitive_text


def snapshot_for_engine(engine: Any, *, max_nodes: int = 2000) -> dict[str, object]:
    graph = getattr(engine, "code_graph", None)
    status = graph_status_payload(graph)
    result: dict[str, object] = {**status, "nodes": [], "edges": [], "communities": []}
    if graph is None:
        return result
    nodes, edges, stats, cut = graph.export_snapshot(max_nodes=max_nodes)
    result.update(safe_graph_stats(stats))
    memberships: dict[str, str] = {}
    communities: list[dict[str, object]] = []
    visible = {node.id for node in nodes}
    raw_groups = stats.get("communities", [])
    if isinstance(raw_groups, list):
        for members in raw_groups:
            if not isinstance(members, list) or not any(member in visible for member in members):
                continue
            group = "community-" + hashlib.sha256("|".join(sorted(members)).encode()).hexdigest()[:12]
            communities.append({"id": group, "title": f"Comunidad {len(communities) + 1}", "source": "graph"})
            memberships.update((member, group) for member in members if member in visible)
    output_nodes = []
    line_counts = integer_metadata(stats.get("file_line_counts"))
    ceilings = integer_metadata(stats.get("loc_ceilings"), minimum=1)
    for node in nodes:
        row = safe_graph_node(node)
        if node.path in line_counts:
            row["loc"] = line_counts[node.path]
        if node.path in ceilings:
            row.update(locCeiling=ceilings[node.path], locCeilingSource=CEILING_SOURCE)
        row.update(
            riskScore=safe_float(node.risk_score),
            testCoverage=node.test_coverage,
            description=redact_sensitive_text(node.docstring_head, 400) if node.docstring_head else None,
            community=memberships.get(node.id),
        )
        output_nodes.append(row)
    result.update(
        nodes=output_nodes,
        edges=[safe_graph_edge(edge) for edge in edges],
        communities=communities,
        builtAt=stats.get("built_at"),
        truncated=bool(stats.get("truncated")) or cut,
        exportTruncated=cut,
    )
    return result
