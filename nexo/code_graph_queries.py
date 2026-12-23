"""Deterministic graph traversals over one caller-held graph revision."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping

from nexo.code_graph_contracts import EdgeKind, GraphBackend, GraphNode
from nexo.code_graph_ts import language_family

_DEP_EDGE_KINDS = (EdgeKind.IMPORTS, EdgeKind.CALLS)


def traverse_paths(
    backend: GraphBackend,
    nodes: Mapping[str, GraphNode],
    start: set[str],
    seeds: list[str],
    depth: int,
    *,
    direction: str,
    kinds: tuple[EdgeKind, ...] | None,
    same_language: bool,
) -> list[str]:
    families = {language_family(p) for p in start}
    visited = set(seeds)
    frontier = sorted(visited)
    neighbor = backend.neighbors_out if direction == "out" else backend.neighbors_in
    edge_kinds = kinds if kinds is not None else _DEP_EDGE_KINDS
    result: list[str] = []
    result_seen: set[str] = set()
    for _ in range(int(depth)):
        nxt: list[str] = []
        for nid in frontier:
            # sorted(): el orden de vecinos no esta garantizado entre backends.
            for other in sorted(neighbor(nid, edge_kinds)):
                if other in visited:
                    continue
                visited.add(other)
                node = nodes.get(other)
                if same_language and node is not None and language_family(node.path) not in families:
                    continue
                nxt.append(other)
                if node is not None and node.path not in start and node.path not in result_seen:
                    result_seen.add(node.path)
                    result.append(node.path)
        frontier = nxt
        if not frontier:
            break
    return result


def dependency_path(
    backend: GraphBackend,
    start: str,
    end: str,
    *,
    max_visited: int,
    truncated: bool,
) -> tuple[list[str] | None, bool]:
    cap = max(1, min(int(max_visited), 20_000))
    parents = {start: start}
    pending = deque([start])
    kinds = (EdgeKind.IMPORTS, EdgeKind.CALLS, EdgeKind.INHERITS, EdgeKind.CONFIGURED_BY)
    while pending:
        current = pending.popleft()
        if current == end:
            path = [end]
            while path[-1] != start:
                path.append(parents[path[-1]])
            return list(reversed(path)), truncated
        for other in sorted(backend.neighbors_out(current, kinds)):
            if other in parents:
                continue
            if len(parents) >= cap:
                return None, True
            parents[other] = current
            pending.append(other)
    return None, truncated


def call_chain(backend: GraphBackend, func_id: str, depth: int) -> list[str]:
    if not backend.has_node(func_id):
        return []
    visited = {func_id}
    frontier = [func_id]
    chain: list[str] = []
    for _ in range(int(depth)):
        nxt: list[str] = []
        for nid in frontier:
            for callee in sorted(backend.neighbors_out(nid, (EdgeKind.CALLS,))):
                if callee in visited:
                    continue
                visited.add(callee)
                nxt.append(callee)
                chain.append(callee)
        frontier = nxt
        if not frontier:
            break
    return chain
