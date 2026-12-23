from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from nexo.code_graph_contracts import CommunitySummary, GraphConfig, GraphNode, GraphRetrievalResult
from nexo.storage import atomic_write_json

TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{2,}")
SUMMARY_SCHEMA_VERSION = 1
MIN_COMMUNITY_SIZE = 3
LLMAdapter = Callable[[str], str]

# Stopwords ASCII (el texto se des-acentua antes de tokenizar, asi "cual" cubre
# "cual"). Mezcla minima ES/EN para que el match lexico de la busqueda global no se
# ahogue en palabras vacias: "cual es la arquitectura de seguridad" -> {arquitectura,
# seguridad}. Sin esto, ademas, las palabras acentuadas se partian y no matcheaban.
_STOPWORDS = frozenset(
    {
        "los",
        "las",
        "una",
        "unos",
        "unas",
        "del",
        "que",
        "cual",
        "cuales",
        "como",
        "para",
        "por",
        "con",
        "sin",
        "sobre",
        "esta",
        "este",
        "estos",
        "estas",
        "son",
        "ser",
        "the",
        "and",
        "are",
        "for",
        "with",
        "this",
        "that",
        "these",
        "those",
        "what",
        "which",
        "how",
    }
)
_SYNONYMS = {
    "arquitectura": {"architecture", "runtime", "core"},
    "seguridad": {"security", "risk", "approval", "approvals"},
    "riesgo": {"risk", "security"},
    "aprobacion": {"approval", "approvals"},
    "aprobaciones": {"approval", "approvals"},
    "memoria": {"memory", "learning"},
    "configuracion": {"config", "settings", "configuration"},
}


_UNSET: Any = object()


class GraphCommunityDetector:
    def detect(self, graph: object, *, backend_communities: Any = _UNSET) -> list[list[str]]:
        """Comunidades del grafo. ``backend_communities`` permite pasar el resultado ya calculado del backend
        (``[]`` si no lo soporta) para no ejecutar dos veces un algoritmo caro."""
        if graph is None or not _graph_ready(graph):
            return []
        backend = getattr(graph, "backend", None)
        communities = getattr(backend, "communities", None)
        if backend_communities is not _UNSET:
            found = backend_communities or []
            if found:
                normalized = [
                    list(dict.fromkeys(str(node_id) for node_id in community)) for community in found if community
                ]
                return self._coalesce_small_communities(graph, normalized)
        elif callable(communities):
            try:
                found = communities()
            except NotImplementedError:
                found = []
            except Exception:
                found = []
            if found:
                normalized = [
                    list(dict.fromkeys(str(node_id) for node_id in community)) for community in found if community
                ]
                return self._coalesce_small_communities(graph, normalized)
        return self._by_directory(graph)

    def _coalesce_small_communities(self, graph: object, communities: list[list[str]]) -> list[list[str]]:
        kept: list[list[str]] = []
        small_by_directory: dict[str, list[str]] = {}
        leftovers: list[str] = []
        seen: set[str] = set()

        for community in communities:
            unique = [node_id for node_id in dict.fromkeys(community) if node_id not in seen]
            if not unique:
                continue
            seen.update(unique)
            if len(unique) >= MIN_COMMUNITY_SIZE:
                kept.append(sorted(unique))
                continue
            key = self._directory_key(graph, unique)
            if key:
                small_by_directory.setdefault(key, []).extend(unique)
            else:
                leftovers.extend(unique)

        for _key, node_ids in sorted(small_by_directory.items()):
            unique = sorted(dict.fromkeys(node_ids))
            if len(unique) >= MIN_COMMUNITY_SIZE:
                kept.append(unique)
            else:
                leftovers.extend(unique)

        if len(leftovers) >= MIN_COMMUNITY_SIZE:
            kept.append(sorted(dict.fromkeys(leftovers)))
        else:
            kept.extend([node_id] for node_id in sorted(dict.fromkeys(leftovers)))
        return sorted(kept, key=lambda community: (community[0] if community else "", len(community)))

    @staticmethod
    def _directory_key(graph: object, node_ids: list[str]) -> str:
        for node_id in node_ids:
            node = _get_node(graph, node_id)
            if node is None:
                continue
            parts = str(node.path).replace("\\", "/").split("/")
            return "/".join(parts[:2]) if len(parts) > 1 else parts[0]
        return ""

    def _by_directory(self, graph: object) -> list[list[str]]:
        groups: dict[str, list[str]] = {}
        for node_id in _all_node_ids(graph):
            node = _get_node(graph, node_id)
            if node is None:
                continue
            parts = str(node.path).replace("\\", "/").split("/")
            key = "/".join(parts[:2]) if len(parts) > 1 else parts[0]
            groups.setdefault(key, []).append(node_id)
        return [sorted(nodes) for _, nodes in sorted(groups.items()) if nodes]


class CommunitySummaryStore:
    def __init__(self, directory: Path | None) -> None:
        self.directory = directory

    @classmethod
    def for_graph(cls, graph: object) -> CommunitySummaryStore:
        directory: Path | None = None
        graph_file = getattr(graph, "graph_file", None)
        if callable(graph_file):
            try:
                path = graph_file()
            except Exception:
                path = None
            if isinstance(path, Path):
                directory = path.parent / "communities"
        return cls(directory)

    def save_all(self, summaries: Iterable[CommunitySummary]) -> None:
        if self.directory is None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        for summary in summaries:
            atomic_write_json(self.directory / f"{summary.community_id}.json", _summary_to_dict(summary))

    def load_all(self) -> list[CommunitySummary]:
        if self.directory is None or not self.directory.exists():
            return []
        loaded: list[CommunitySummary] = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            summary = _summary_from_dict(payload)
            if summary is not None:
                loaded.append(summary)
        return loaded


class CommunitySummarizer:
    def __init__(
        self, graph: object, *, llm_adapter: LLMAdapter | None = None, generated_by: str = "ollama:llama3"
    ) -> None:
        self.graph = graph
        self.llm_adapter = llm_adapter
        # Etiqueta para CommunitySummary.generated_by SOLO cuando el LLM produce el
        # texto. El camino fallback siempre marca "fallback_heuristic" aparte, asi que
        # esta etiqueta nunca miente sobre quien genero el resumen.
        self.generated_by = generated_by

    def summarize(self, communities: list[list[str]]) -> list[CommunitySummary]:
        summaries: list[CommunitySummary] = []
        for index, member_node_ids in enumerate(communities):
            nodes = [node for node_id in member_node_ids if (node := _get_node(self.graph, node_id)) is not None]
            if not nodes:
                continue
            community_id = f"community_{index:04d}"
            fallback = self._fallback_summary(nodes)
            title, text, generated_by = fallback
            if self.llm_adapter is not None:
                prompt = self._prompt_for(nodes)
                try:
                    response = self.llm_adapter(prompt).strip()
                except Exception:
                    response = ""
                if response:
                    title, text = _split_llm_summary(response, default_title=title)
                    generated_by = self.generated_by
            summaries.append(
                CommunitySummary(
                    community_id=community_id,
                    member_node_ids=list(member_node_ids),
                    member_paths=sorted({node.path for node in nodes}),
                    title=title,
                    summary=text,
                    keywords=_keywords_for(nodes),
                    generated_by=generated_by,
                    generated_at=_now_iso(),
                )
            )
        return summaries

    def _fallback_summary(self, nodes: list[GraphNode]) -> tuple[str, str, str]:
        paths = sorted({node.path for node in nodes})
        keywords = _keywords_for(nodes)
        common = ", ".join(keywords[:5]) or "codigo"
        title = _title_from_paths(paths, common)
        docstrings = [node.docstring_head for node in nodes if node.docstring_head]
        head = f"Zona con {len(paths)} archivo(s) y {len(nodes)} nodo(s), centrada en {common}."
        if docstrings:
            head += " Senales: " + "; ".join(docstrings[:2])
        return title, head, "fallback_heuristic"

    def _prompt_for(self, nodes: list[GraphNode]) -> str:
        lines = ["Resume esta comunidad de codigo en 2-4 frases. No inventes contenido."]
        for node in nodes[:80]:
            doc = f" - {node.docstring_head}" if node.docstring_head else ""
            lines.append(f"- {node.kind.value}: {node.path}::{node.name}{doc}")
        return "\n".join(lines)


class GraphRAGRetriever:
    def __init__(self, graph: object, summaries: list[CommunitySummary], *, config: GraphConfig | None = None) -> None:
        self.graph = graph
        self.summaries = summaries
        self.config = config or getattr(graph, "config", GraphConfig())
        # Indice nodo -> comunidad para enriquecer el local search con su contexto.
        self._community_by_node: dict[str, CommunitySummary] = {}
        for summary in summaries:
            for node_id in summary.member_node_ids:
                self._community_by_node.setdefault(node_id, summary)

    def search(self, query: str, *, mode: str = "global", limit: int = 5) -> GraphRetrievalResult:
        selected_mode = "local" if mode == "local" else "global"
        # Kill-switch + contrato "sin summaries -> fallback": con flag OFF, grafo no
        # listo, o sin summaries (Dream aun no corrio), se devuelve vacio para AMBOS
        # modos y el caller cae al retrieval lexico normal. Nunca bloquea.
        if not self.config.graphrag_enabled or not self.summaries or not _graph_ready(self.graph):
            return GraphRetrievalResult(mode=selected_mode)
        if selected_mode == "local":
            return self._local_search(query, limit=limit)
        return self._global_search(query, limit=limit)

    def _global_search(self, query: str, *, limit: int) -> GraphRetrievalResult:
        if not self.summaries:
            return GraphRetrievalResult(mode="global")
        scored = [(self._score_summary(query, summary), summary) for summary in self.summaries]
        hits = [
            summary for score, summary in sorted(scored, key=lambda item: (-item[0], item[1].community_id)) if score > 0
        ]
        selected = hits[:limit]
        expanded_paths = sorted({path for summary in selected for path in summary.member_paths})
        return GraphRetrievalResult(mode="global", community_hits=selected, expanded_paths=expanded_paths)

    def _local_search(self, query: str, *, limit: int) -> GraphRetrievalResult:
        tokens = _tokens(query)
        hits: list[tuple[int, GraphNode]] = []
        for node_id in _all_node_ids(self.graph):
            node = _get_node(self.graph, node_id)
            if node is None:
                continue
            haystack = _tokens(f"{node.path} {node.name} {node.docstring_head or ''}")
            score = len(tokens & haystack)
            if score:
                hits.append((score, node))
        nodes = [node for _, node in sorted(hits, key=lambda item: (-item[0], item[1].id))[:limit]]
        expanded = sorted({node.path for node in nodes})
        community_hits: list[CommunitySummary] = []
        seen_communities: set[str] = set()
        for node in nodes:
            summary = self._community_by_node.get(node.id)
            if summary is not None and summary.community_id not in seen_communities:
                seen_communities.add(summary.community_id)
                community_hits.append(summary)
            try:
                sub_nodes, _edges = self.graph.export_subgraph(
                    node.id, max_nodes=min(self.config.subgraph_export_cap, 20)
                )
            except Exception:
                sub_nodes = []
            expanded.extend(getattr(sub_node, "path", "") for sub_node in sub_nodes)
        return GraphRetrievalResult(
            mode="local",
            community_hits=community_hits,
            node_hits=nodes,
            expanded_paths=sorted(path for path in set(expanded) if path),
        )

    @staticmethod
    def _score_summary(query: str, summary: CommunitySummary) -> int:
        query_tokens = _tokens(query)
        text_tokens = _tokens(
            " ".join([summary.title, summary.summary, " ".join(summary.keywords), " ".join(summary.member_paths)])
        )
        return len(query_tokens & text_tokens)


def summarize_graph_communities(
    graph: object,
    *,
    config: GraphConfig | None = None,
    llm_adapter: LLMAdapter | None = None,
    persist: bool = True,
) -> list[CommunitySummary]:
    cfg = config or getattr(graph, "config", GraphConfig())
    if not cfg.graphrag_enabled or not cfg.graphrag_summarize_in_dream or not _graph_ready(graph):
        return []
    communities = GraphCommunityDetector().detect(graph)
    summaries = CommunitySummarizer(graph, llm_adapter=llm_adapter).summarize(communities)
    if persist:
        CommunitySummaryStore.for_graph(graph).save_all(summaries)
    return summaries


def _graph_ready(graph: object) -> bool:
    ready = getattr(graph, "is_ready", None)
    if not callable(ready):
        return False
    try:
        return bool(ready())
    except Exception:
        return False


def _all_node_ids(graph: object) -> list[str]:
    backend = getattr(graph, "backend", None)
    all_node_ids = getattr(backend, "all_node_ids", None)
    if callable(all_node_ids):
        try:
            return [str(item) for item in all_node_ids()]
        except Exception:
            return []
    all_node_ids = getattr(graph, "all_node_ids", None)
    if callable(all_node_ids):
        try:
            return [str(item) for item in all_node_ids()]
        except Exception:
            return []
    return []


def _get_node(graph: object, node_id: str) -> GraphNode | None:
    get_node = getattr(graph, "get_node", None)
    if not callable(get_node):
        return None
    try:
        node = get_node(node_id)
    except Exception:
        return None
    return node if isinstance(node, GraphNode) else None


def _summary_to_dict(summary: CommunitySummary) -> dict[str, object]:
    return {
        "version": SUMMARY_SCHEMA_VERSION,
        "community_id": summary.community_id,
        "member_node_ids": list(summary.member_node_ids),
        "member_paths": list(summary.member_paths),
        "title": summary.title,
        "summary": summary.summary,
        "keywords": list(summary.keywords),
        "generated_by": summary.generated_by,
        "generated_at": summary.generated_at,
    }


def _summary_from_dict(payload: object) -> CommunitySummary | None:
    if not isinstance(payload, dict) or int(payload.get("version", 0) or 0) != SUMMARY_SCHEMA_VERSION:
        return None
    try:
        return CommunitySummary(
            community_id=str(payload["community_id"]),
            member_node_ids=[str(item) for item in payload.get("member_node_ids", [])],
            member_paths=[str(item) for item in payload.get("member_paths", [])],
            title=str(payload.get("title", "")),
            summary=str(payload.get("summary", "")),
            keywords=[str(item) for item in payload.get("keywords", [])],
            generated_by=str(payload.get("generated_by", "")),
            generated_at=str(payload.get("generated_at", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _keywords_for(nodes: list[GraphNode]) -> list[str]:
    counter: Counter[str] = Counter()
    for node in nodes:
        counter.update(_tokens(f"{node.path} {node.name} {node.docstring_head or ''}"))
    return [token for token, _count in counter.most_common(12)]


def _deaccent(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def _tokens(text: str) -> set[str]:
    tokens = {
        token for token in TOKEN_RE.findall(_deaccent(text).lower()) if len(token) > 2 and token not in _STOPWORDS
    }
    expanded = set(tokens)
    for token in tokens:
        expanded.update(_SYNONYMS.get(token, ()))
    return expanded


def _title_from_paths(paths: list[str], fallback: str) -> str:
    if not paths:
        return fallback.title()
    common = paths[0].split("/", 1)[0]
    if len(paths) > 1 and all(path.startswith(common + "/") for path in paths):
        return common.replace("_", " ").title()
    return Path(paths[0]).stem.replace("_", " ").title()


def _split_llm_summary(text: str, *, default_title: str) -> tuple[str, str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return default_title, ""
    if len(lines) == 1:
        return default_title, lines[0][:800]
    return lines[0][:120], " ".join(lines[1:])[:1200]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
