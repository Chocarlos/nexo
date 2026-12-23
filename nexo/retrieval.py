from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

from nexo.embeddings import LocalEmbeddingStore
from nexo.graphrag import CommunitySummaryStore, GraphRAGRetriever
from nexo.inventory import ChunkReference, IndexFileEntry, ProjectInventory
from nexo.learning import LearningProfile

INTENT_WEIGHTS = {
    "debug": {"log": 0.30, "error_artifact": 0.28, "config": 0.08, "entry_point": 0.14, "source": 0.18, "test": 0.12},
    "architecture": {"documentation": 0.30, "entry_point": 0.24, "config": 0.16, "source": 0.10, "test": 0.05},
    "function": {"source": 0.26, "entry_point": 0.16, "test": 0.12, "documentation": 0.05},
    "generate": {"source": 0.26, "test": 0.14, "entry_point": 0.08, "documentation": 0.02, "config": 0.02},
    "review": {"source": 0.22, "test": 0.20, "config": 0.05, "documentation": 0.02},
    "general": {"source": 0.16, "entry_point": 0.14, "documentation": 0.10, "config": 0.08, "test": 0.06},
}
CHUNK_LIMITS_BY_INTENT = {
    "debug": 3,
    "generate": 2,
    "review": 2,
    "architecture": 2,
    "function": 2,
    "general": 1,
}
SUMMARY_CHAR_BUDGET = 600
FOLDER_SUMMARY_BUDGET = 300
FILE_OVERVIEW_BUDGET = 400
ACTIVE_CONTEXT_BUDGET = 1200
EMBEDDING_STATUS_BUDGET = 160
CHUNK_CONTENT_BUDGETS = (1800, 1300, 900, 700)
FileScoreCacheKey = tuple[
    str,
    str,
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
]


@dataclass(frozen=True)
class RetrievalChunk:
    path: str
    label: str
    reason: str
    score: float
    start_line: int
    end_line: int
    content: str


@dataclass(frozen=True)
class RetrievalPackage:
    intent: str
    project_summary: str
    folder_summaries: list[str]
    file_overview: str
    assembled_context: str
    selected_paths: list[str]
    approx_tokens: int


@dataclass(frozen=True)
class QueryClues:
    tokens: set[str]
    file_hints: tuple[str, ...]
    line_hints: dict[str, tuple[int, ...]]


@dataclass(frozen=True)
class RetrievalProfile:
    task_kind: str
    intent: str
    target_paths: tuple[str, ...]
    reference_paths: tuple[str, ...]
    output_paths: tuple[str, ...]
    priority_paths: tuple[str, ...]
    recent_paths: tuple[str, ...]
    focus_directories: tuple[str, ...]
    top_file_limit: int
    folder_summary_limit: int
    max_chunks: int


class RetrievalEngine:
    def __init__(
        self,
        inventory: ProjectInventory,
        *,
        embedding_store: LocalEmbeddingStore | None = None,
        learning_profile: LearningProfile | None = None,
        code_graph: object | None = None,
    ) -> None:
        self.inventory = inventory
        self.snapshot = inventory.snapshot
        self.embedding_store = embedding_store
        self.learning_profile = learning_profile or LearningProfile.empty()
        self.code_graph = code_graph
        self._chunk_content_cache: dict[str, str] = {}
        self._file_score_cache: dict[FileScoreCacheKey, float] = {}

    @staticmethod
    def _normalize_cache_key(raw_key: str) -> str:
        return raw_key.replace("\\", "/").lower()

    def assemble(
        self,
        *,
        query: str,
        mode: str,
        active_context: str,
        max_chunks: int,
        max_chars: int,
        max_tokens: int,
        priority_paths: tuple[str, ...] = (),
        task_kind: str = "",
        target_paths: tuple[str, ...] = (),
        reference_paths: tuple[str, ...] = (),
        output_paths: tuple[str, ...] = (),
        recent_paths: tuple[str, ...] = (),
    ) -> RetrievalPackage:
        profile = self._build_profile(
            query=query,
            mode=mode,
            task_kind=task_kind,
            target_paths=target_paths,
            reference_paths=reference_paths,
            output_paths=output_paths,
            priority_paths=priority_paths,
            recent_paths=recent_paths,
        )
        clues = self._extract_clues(query)
        selected = self._select_chunks(
            query,
            profile,
            clues=clues,
            max_chunks=min(max_chunks, profile.max_chunks),
        )
        summary_budget = min(SUMMARY_CHAR_BUDGET, max(180, max_chars // 5))
        folder_summary_budget = min(FOLDER_SUMMARY_BUDGET, max(120, max_chars // 8))
        file_overview_budget = min(FILE_OVERVIEW_BUDGET, max(160, max_chars // 6))
        active_context_budget = min(ACTIVE_CONTEXT_BUDGET, max(220, max_chars // 5))
        embedding_status_budget = min(EMBEDDING_STATUS_BUDGET, max(80, max_chars // 16))

        project_summary = self.inventory.project_summary_text()[:summary_budget]
        folder_summaries = [
            summary[:folder_summary_budget]
            for summary in list(self.inventory.folder_summary_texts().values())[: profile.folder_summary_limit]
        ]
        graph_context, graph_paths = self._graphrag_context(query, profile)
        file_lines = [
            f"- {path}" for path in self._top_files(profile, clues=clues, query=query, limit=profile.top_file_limit)
        ]
        file_overview = self._clip_component("\n".join(file_lines) or "- Ninguno", file_overview_budget)
        active_context_text = self._clip_component(active_context, active_context_budget) if active_context else ""
        embedding_status_text = ""
        if self.embedding_store and self.embedding_store.enabled:
            status = self.embedding_store.status()
            embedding_status_text = self._clip_component(
                f"Embeddings locales: {status.backend} ({status.detail})",
                embedding_status_budget,
            )
        chunk_budget = self._chunk_context_budget(
            max_chars=max_chars,
            project_summary=project_summary,
            folder_summaries=folder_summaries,
            file_overview=file_overview,
            active_context=active_context_text,
            embedding_status=embedding_status_text,
        )
        chunk_sections = self._chunk_sections(selected, chunk_budget)

        sections = [
            f"Intento inferido: {profile.intent}",
            f"Perfil de recuperacion: {profile.task_kind}",
            "Resumen del proyecto:",
            project_summary,
            "Archivos priorizados:",
            file_overview,
        ]
        if folder_summaries:
            sections.append("Resumenes por carpeta:")
            sections.append("\n\n".join(folder_summaries[: profile.folder_summary_limit]))
        if graph_context:
            sections.append("GraphRAG estructural:")
            sections.append(graph_context)
        if active_context_text:
            sections.append("Contexto manual activo:")
            sections.append(active_context_text)
        if embedding_status_text:
            sections.append(embedding_status_text)

        if chunk_sections:
            sections.append("Fragmentos relevantes:")
            sections.extend(chunk_sections)

        assembled = self._fit_budget("\n\n".join(sections), max_chars=max_chars, max_tokens=max_tokens)
        return RetrievalPackage(
            intent=profile.intent,
            project_summary=project_summary,
            folder_summaries=folder_summaries,
            file_overview="\n".join(file_lines),
            assembled_context=assembled,
            selected_paths=self._merge_selected_paths([item.path for item in selected], graph_paths),
            approx_tokens=self._approx_tokens(assembled),
        )

    def _validate_summaries_vigentes(self, summaries: list) -> list:
        # NEXO-AUDIT-012: valida la vigencia de los community summaries persistidos
        # contra el inventory ACTUAL (fuente de verdad del repo). Descarta member_paths
        # que ya no existen (stale tras refactor o forjados/envenenados) y los summaries
        # sin ningun path vigente, antes de inyectarlos como evidencia estructural al
        # prompt. Defensivo: ante cualquier fallo devuelve los summaries sin tocar.
        try:
            known = {entry.path for entry in self.snapshot.files}
        except Exception:
            return summaries
        if not known:
            return summaries
        validated = []
        for summary in summaries:
            live_paths = [path for path in summary.member_paths if path in known]
            if not live_paths:
                continue
            validated.append(replace(summary, member_paths=live_paths))
        return validated

    def _graphrag_context(self, query: str, profile: RetrievalProfile) -> tuple[str, list[str]]:
        graph = self.code_graph
        if graph is None or profile.intent not in {"architecture", "function"}:
            return "", []
        config = getattr(graph, "config", None)
        if not getattr(config, "graphrag_enabled", False):
            return "", []
        try:
            summaries = CommunitySummaryStore.for_graph(graph).load_all()
            summaries = self._validate_summaries_vigentes(summaries)
            if not summaries:
                return "", []
            mode = "global" if profile.intent == "architecture" else "local"
            result = GraphRAGRetriever(graph, summaries, config=config).search(query, mode=mode)
        except Exception:
            return "", []
        if not result.community_hits and not result.node_hits:
            return "", result.expanded_paths[:10]
        lines = [f"Modo: {result.mode}"]
        for summary in result.community_hits[:3]:
            lines.append(f"- {summary.title}: {summary.summary[:220]}")
        if result.node_hits:
            lines.append("Nodos cercanos:")
            lines.extend(f"- {node.path}::{node.name}" for node in result.node_hits[:5])
        paths = result.expanded_paths[:10]
        if paths:
            lines.append("Paths expandidos:")
            lines.extend(f"- {path}" for path in paths)
        return "\n".join(lines), paths

    @staticmethod
    def _merge_selected_paths(primary: list[str], secondary: list[str]) -> list[str]:
        merged: list[str] = []
        for path in [*primary, *secondary]:
            if path and path not in merged:
                merged.append(path)
        return merged

    def _select_chunks(
        self,
        query: str,
        profile: RetrievalProfile,
        *,
        clues: QueryClues,
        max_chunks: int,
    ) -> list[RetrievalChunk]:
        weighted: list[tuple[float, RetrievalChunk]] = []
        for entry in self.snapshot.files:
            explicit_rank = self._explicit_path_rank(entry.path, profile, clues)
            file_score = self._file_score(entry, clues, profile, query=query)
            if file_score <= 0:
                if explicit_rank is None:
                    continue
                file_score = 0.01
            if entry.chunk_refs:
                for ref in entry.chunk_refs:
                    content = self._chunk_content(ref)
                    chunk_score = self._chunk_score(
                        entry,
                        ref,
                        content,
                        query=query,
                        clues=clues,
                        profile=profile,
                    )
                    if chunk_score <= 0:
                        if explicit_rank is None:
                            continue
                        chunk_score = file_score
                    weighted.append(
                        (
                            chunk_score,
                            RetrievalChunk(
                                path=entry.path,
                                label=ref.label,
                                reason=self._reason(entry, ref, profile, clues),
                                score=chunk_score,
                                start_line=ref.start_line,
                                end_line=ref.end_line,
                                content=content[:2400],
                            ),
                        )
                    )
            else:
                weighted.append(
                    (
                        file_score,
                        RetrievalChunk(
                            path=entry.path,
                            label=entry.summary,
                            reason=self._reason(entry, None, profile, clues),
                            score=file_score,
                            start_line=1,
                            end_line=1,
                            content=entry.summary,
                        ),
                    )
                )

        weighted.sort(key=lambda item: (-item[0], item[1].path, item[1].start_line))
        deduped: list[RetrievalChunk] = []
        seen: set[str] = set()
        file_counts: dict[str, int] = {}
        per_file_limit = CHUNK_LIMITS_BY_INTENT.get(profile.intent, 1)

        pinned_paths: set[str] = set()
        pinned = sorted(
            (
                (self._explicit_path_rank(item.path, profile, clues), score, item)
                for score, item in weighted
                if self._explicit_path_rank(item.path, profile, clues) is not None
            ),
            key=lambda item: (item[0], -item[1], item[2].path, item[2].start_line),
        )
        for _, _, item in pinned:
            if item.path in pinned_paths:
                continue
            key = f"{item.path}:{item.start_line}:{item.end_line}:{item.label}"
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
            pinned_paths.add(item.path)
            file_counts[item.path] = file_counts.get(item.path, 0) + 1
            if len(deduped) >= max_chunks:
                return deduped

        for _, item in weighted:
            key = f"{item.path}:{item.start_line}:{item.end_line}:{item.label}"
            if key in seen:
                continue
            if file_counts.get(item.path, 0) >= per_file_limit:
                continue
            seen.add(key)
            deduped.append(item)
            file_counts[item.path] = file_counts.get(item.path, 0) + 1
            if len(deduped) >= max_chunks:
                break
        return deduped

    def _top_files(
        self,
        profile: RetrievalProfile,
        *,
        clues: QueryClues,
        query: str,
        limit: int,
    ) -> list[str]:
        scored = [(self._file_score(entry, clues, profile, query=query), entry) for entry in self.snapshot.files]
        pinned = sorted(
            (
                (self._explicit_path_rank(entry.path, profile, clues), score, entry)
                for score, entry in scored
                if self._explicit_path_rank(entry.path, profile, clues) is not None
            ),
            key=lambda item: (item[0], -item[1], item[2].path),
        )
        ranked = sorted(
            ((score, entry) for score, entry in scored if score > 0),
            key=lambda item: (-item[0], item[1].path),
        )
        paths: list[str] = []
        for _, _, entry in pinned:
            if entry.path not in paths:
                paths.append(entry.path)
            if len(paths) >= limit:
                return paths
        for _, entry in ranked:
            if entry.path in paths:
                continue
            paths.append(entry.path)
            if len(paths) >= limit:
                break
        return paths

    def _file_score(
        self,
        entry: IndexFileEntry,
        clues: QueryClues,
        profile: RetrievalProfile,
        *,
        query: str,
    ) -> float:
        cache_key = (
            self._normalize_cache_key(entry.path),
            profile.task_kind,
            query.lower(),
            tuple(self._normalize_cache_key(path) for path in profile.priority_paths),
            tuple(self._normalize_cache_key(path) for path in profile.target_paths),
            tuple(self._normalize_cache_key(path) for path in profile.reference_paths),
            tuple(self._normalize_cache_key(path) for path in profile.output_paths),
        )
        if cache_key in self._file_score_cache:
            return self._file_score_cache[cache_key]
        structural = self._structural_score(entry, profile.intent)
        keyword = self._keyword_score(clues, entry.keywords, entry.path, entry.summary)
        semantic = self._semantic_score(
            query=query,
            cache_key=self._normalize_cache_key(f"file::{entry.path}"),
            text=self._file_semantic_text(entry),
        )
        historical = self._historical_risk_score(entry.path)
        priority_bonus = self._priority_bonus(entry.path, profile.priority_paths)
        file_hint_bonus = self._file_hint_bonus(entry.path, clues)
        exact_bonus = self._exact_path_bonus(entry.path, clues, query)
        dependency_bonus = self._dependency_bonus(entry, clues)
        task_bonus = self._task_profile_bonus(entry, profile, clues)
        recent_bonus = 0.16 if entry.path in profile.recent_paths else 0.0
        total = (
            semantic * 0.5
            + keyword * 0.3
            + structural * 0.2
            + historical * 0.18
            + file_hint_bonus
            + priority_bonus
            + exact_bonus
            + dependency_bonus
            + task_bonus
            + recent_bonus
        )
        normalized_total = max(0.0, total)
        if self._regression_count(entry.path) >= 2:
            normalized_total *= 1.4
        self._file_score_cache[cache_key] = normalized_total
        return normalized_total

    def _chunk_score(
        self,
        entry: IndexFileEntry,
        ref: ChunkReference,
        content: str,
        *,
        query: str,
        clues: QueryClues,
        profile: RetrievalProfile,
    ) -> float:
        structural = min(
            1.0, self._structural_score(entry, profile.intent) + (0.08 if ref.kind in {"function", "class"} else 0.0)
        )
        keyword = self._keyword_score(clues, ref.keywords, ref.label, ref.summary, content[:500])
        semantic = self._semantic_score(
            query=query,
            cache_key=self._normalize_cache_key(ref.chunk_id),
            text=f"{ref.label}\n{ref.summary}\n{content}",
        )
        historical = self._historical_risk_score(entry.path)
        exact_bonus = self._exact_path_bonus(entry.path, clues, query)
        dependency_bonus = self._dependency_bonus(entry, clues)
        hint_bonus = (
            self._file_hint_bonus(entry.path, clues)
            + self._line_hint_bonus(entry.path, ref, clues)
            + self._priority_bonus(entry.path, profile.priority_paths)
        )
        task_bonus = self._task_profile_bonus(entry, profile, clues)
        recent_bonus = 0.16 if entry.path in profile.recent_paths else 0.0
        total = (
            semantic * 0.5
            + keyword * 0.3
            + structural * 0.2
            + historical * 0.18
            + hint_bonus
            + exact_bonus
            + dependency_bonus
            + task_bonus
            + recent_bonus
        )
        if self._regression_count(entry.path) >= 2:
            total *= 1.4
        return max(0.0, total)

    def _structural_score(self, entry: IndexFileEntry, intent: str) -> float:
        weights = INTENT_WEIGHTS.get(intent, INTENT_WEIGHTS["general"])
        dynamic_weights = self.learning_profile.intent_weight_override_map.get(intent, {})
        return min(1.0, entry.score + weights.get(entry.category, 0.0) + dynamic_weights.get(entry.category, 0.0))

    @staticmethod
    def _keyword_score(clues: QueryClues, keywords: list[str], *texts: str) -> float:
        overlap = len(clues.tokens.intersection(set(keywords)))
        lowered_text = " ".join(text.lower() for text in texts if text)
        direct_mentions = sum(1 for token in clues.tokens if token in lowered_text)
        return min(1.0, overlap * 0.20 + direct_mentions * 0.18)

    def _semantic_score(self, *, query: str, cache_key: str, text: str) -> float:
        normalized_cache_key = self._normalize_cache_key(cache_key)
        if self.embedding_store:
            score = self.embedding_store.similarity(query=query, cache_key=normalized_cache_key, text=text)
            if score != 0:
                return score
        return SequenceMatcher(None, query.lower(), text.lower()).ratio()

    def _chunk_content(self, ref: ChunkReference) -> str:
        cache_key = self._normalize_cache_key(ref.chunk_id)
        if cache_key not in self._chunk_content_cache:
            self._chunk_content_cache[cache_key] = self.inventory.load_chunk_content(ref)
        return self._chunk_content_cache[cache_key]

    @staticmethod
    def _file_semantic_text(entry: IndexFileEntry) -> str:
        chunk_hints = "\n".join(f"{ref.label}: {ref.summary}" for ref in entry.chunk_refs[:4])
        keyword_hints = " ".join(entry.keywords[:12])
        return "\n".join(
            part
            for part in [
                entry.path,
                entry.summary,
                keyword_hints,
                chunk_hints,
            ]
            if part
        )

    def _reason(
        self,
        entry: IndexFileEntry,
        ref: ChunkReference | None,
        profile: RetrievalProfile,
        clues: QueryClues,
    ) -> str:
        reasons = [entry.category]
        if clues.tokens.intersection(entry.keywords):
            reasons.append("keywords")
        if ref and clues.tokens.intersection(ref.keywords):
            reasons.append("chunk_match")
        if self._file_hint_bonus(entry.path, clues) > 0:
            reasons.append("file_hint")
        if self._explicit_path_rank(entry.path, profile, clues) is not None:
            reasons.append("explicit_path")
        if ref and self._line_hint_bonus(entry.path, ref, clues) > 0:
            reasons.append("line_hint")
        if self._historical_risk_score(entry.path) > 0:
            reasons.append("historical_risk")
        if self.learning_profile.intent_weight_override_map.get(profile.intent, {}).get(entry.category, 0.0) > 0:
            reasons.append("learned_weight")
        if self._regression_count(entry.path) >= 2:
            reasons.append("regression")
        if self._task_profile_bonus(entry, profile, clues) > 0.08:
            reasons.append("task_profile")
        if entry.path in profile.recent_paths:
            reasons.append("recent_change")
        if profile.intent == "debug" and entry.category in {"log", "error_artifact", "entry_point", "source", "test"}:
            reasons.append("debug_priority")
        if profile.intent == "generate" and (
            entry.path in profile.reference_paths
            or self._same_focus_directory(entry.path, profile)
            or self._looks_like_related_test(entry.path, profile)
        ):
            reasons.append("generation_reference")
        if profile.intent == "review" and (entry.path in profile.priority_paths or entry.path in profile.recent_paths):
            reasons.append("review_focus")
        if profile.intent == "architecture" and entry.category in {"documentation", "entry_point", "config"}:
            reasons.append("architecture_priority")
        return ", ".join(reasons)

    def _fit_budget(self, text: str, *, max_chars: int, max_tokens: int) -> str:
        trimmed = text
        if len(trimmed) > max_chars:
            trimmed = f"{trimmed[:max_chars]}\n\n[contexto truncado por caracteres]"
        while self._approx_tokens(trimmed) > max_tokens and len(trimmed) > 500:
            trimmed = trimmed[: int(len(trimmed) * 0.85)]
        if self._approx_tokens(trimmed) > max_tokens:
            trimmed = trimmed[: max(400, max_tokens * 4)]
        if trimmed != text:
            trimmed += "\n\n[contexto ajustado por presupuesto]"
        return trimmed

    @staticmethod
    def _clip_component(text: str, budget: int) -> str:
        if len(text) <= budget:
            return text
        head = max(120, budget - 40)
        return f"{text[:head]}\n[...]"

    def _chunk_context_budget(
        self,
        *,
        max_chars: int,
        project_summary: str,
        folder_summaries: list[str],
        file_overview: str,
        active_context: str,
        embedding_status: str,
    ) -> int:
        reserved = (
            len("Intento inferido:\nPerfil de recuperacion:\nResumen del proyecto:\nArchivos priorizados:\n")
            + len(project_summary)
            + len(file_overview)
            + sum(len(item) for item in folder_summaries)
            + len(active_context)
            + len(embedding_status)
            + 400
        )
        return max(1200, max_chars - reserved)

    def _chunk_sections(self, selected: list[RetrievalChunk], chunk_budget: int) -> list[str]:
        if not selected:
            return []
        sections: list[str] = []
        remaining = chunk_budget
        for index, item in enumerate(selected):
            header = f"[{item.path}] {item.label} ({item.start_line}-{item.end_line}) | motivo={item.reason} | score={item.score:.2f}\n"
            content = self._clip_chunk_content(item.content, index)
            section = header + content
            if len(section) <= remaining:
                sections.append(section)
                remaining -= len(section)
                continue
            minimum_budget = max(220, remaining - len(header))
            if minimum_budget <= 120:
                break
            clipped = header + self._clip_component(content, minimum_budget)
            if len(clipped) > remaining and sections:
                break
            sections.append(clipped[:remaining])
            break
        return sections

    @staticmethod
    def _classify_intent(query: str, mode: str) -> str:
        lowered = query.lower()
        if mode == "depuracion" or any(
            token in lowered for token in ["traceback", "error", "debug", "exception", "stack"]
        ):
            return "debug"
        if mode == "revision":
            return "review"
        if any(token in lowered for token in ["arquitectura", "estructura", "repo", "proyecto", "entry point"]):
            return "architecture"
        if any(token in lowered for token in ["funcion", "clase", "donde", "archivo", "modulo", "dependencia"]):
            return "function"
        return "general"

    @staticmethod
    def _tokens(text: str) -> set[str]:
        raw = re.findall(r"[A-Za-z_][A-Za-z0-9_./-]{1,40}", text.lower())
        cleaned = [token.strip("./-") for token in raw if len(token.strip("./-")) > 2]
        return set(cleaned[:20])

    @staticmethod
    def _approx_tokens(text: str) -> int:
        return max(1, math.ceil(len(text) / 4))

    def _extract_clues(self, query: str) -> QueryClues:
        file_hints: list[str] = []
        line_hints: dict[str, tuple[int, ...]] = {}

        for raw_path, raw_line in re.findall(r'File "([^"]+)", line (\d+)', query):
            normalized = self._normalize_hint(raw_path)
            file_hints.append(normalized)
            previous = list(line_hints.get(normalized, ()))
            previous.append(int(raw_line))
            line_hints[normalized] = tuple(sorted(set(previous)))

        generic_pattern = (
            r"([A-Za-z]:[\\/][A-Za-z0-9_./\\-]+\.(?:py|js|jsx|ts|tsx|json|md|toml|ya?ml|sql|go|java|rs)"
            r"|[A-Za-z0-9_./\\-]+\.(?:py|js|jsx|ts|tsx|json|md|toml|ya?ml|sql|go|java|rs))"
        )
        for raw_path in re.findall(generic_pattern, query):
            file_hints.append(self._normalize_hint(raw_path))

        deduped_hints: list[str] = []
        seen: set[str] = set()
        for hint in file_hints:
            if hint in seen:
                continue
            seen.add(hint)
            deduped_hints.append(hint)

        return QueryClues(
            tokens=self._tokens(query),
            file_hints=tuple(deduped_hints),
            line_hints=line_hints,
        )

    @staticmethod
    def _normalize_hint(raw_path: str) -> str:
        return raw_path.replace("\\", "/").strip()

    def _build_profile(
        self,
        *,
        query: str,
        mode: str,
        task_kind: str,
        target_paths: tuple[str, ...],
        reference_paths: tuple[str, ...],
        output_paths: tuple[str, ...],
        priority_paths: tuple[str, ...],
        recent_paths: tuple[str, ...],
    ) -> RetrievalProfile:
        normalized_kind = task_kind or self._task_kind_from_mode(query, mode)
        if normalized_kind == "debug_fix":
            intent = "debug"
            top_file_limit = 4
            folder_summary_limit = 1
            max_chunks = 6
        elif normalized_kind == "generate_module":
            intent = "generate"
            top_file_limit = 4
            folder_summary_limit = 1
            max_chunks = 5
        elif normalized_kind == "review":
            intent = "review"
            top_file_limit = 5
            folder_summary_limit = 2
            max_chunks = 5
        elif normalized_kind == "code_edit":
            intent = "function"
            top_file_limit = 4
            folder_summary_limit = 1
            max_chunks = 5
        else:
            intent = self._classify_intent(query, mode)
            top_file_limit = 6
            folder_summary_limit = 3
            max_chunks = max(CHUNK_LIMITS_BY_INTENT.get(intent, 1), 4)
        normalized_priority = tuple(dict.fromkeys(path.replace("\\", "/") for path in priority_paths if path))
        normalized_targets = tuple(dict.fromkeys(path.replace("\\", "/") for path in target_paths if path))
        normalized_references = tuple(dict.fromkeys(path.replace("\\", "/") for path in reference_paths if path))
        normalized_outputs = tuple(dict.fromkeys(path.replace("\\", "/") for path in output_paths if path))
        normalized_recent = tuple(dict.fromkeys(path.replace("\\", "/") for path in recent_paths if path))
        implicit_priorities = self._existing_related_tests(
            (*normalized_targets, *normalized_references, *normalized_outputs)
        )
        focus_directories = self._focus_directories(normalized_targets, normalized_references, normalized_outputs)
        return RetrievalProfile(
            task_kind=normalized_kind,
            intent=intent,
            target_paths=normalized_targets,
            reference_paths=normalized_references,
            output_paths=normalized_outputs,
            priority_paths=tuple(
                dict.fromkeys([*normalized_priority, *normalized_targets, *normalized_references, *implicit_priorities])
            ),
            recent_paths=normalized_recent,
            focus_directories=focus_directories,
            top_file_limit=top_file_limit,
            folder_summary_limit=folder_summary_limit,
            max_chunks=max_chunks,
        )

    def _task_kind_from_mode(self, query: str, mode: str) -> str:
        lowered = query.lower()
        if mode == "depuracion" or any(
            token in lowered
            for token in ("traceback", "error", "exception", "stack trace", "arregla", "corrige", "soluciona")
        ):
            return "debug_fix"
        if mode == "revision":
            return "review"
        if any(
            token in lowered
            for token in ("crea un modulo", "crear modulo", "nuevo modulo", "/generate", "genera un modulo")
        ):
            return "generate_module"
        return "general"

    @staticmethod
    def _focus_directories(
        target_paths: tuple[str, ...],
        reference_paths: tuple[str, ...],
        output_paths: tuple[str, ...],
    ) -> tuple[str, ...]:
        directories: list[str] = []
        for path in [*target_paths, *reference_paths, *output_paths]:
            parent = PurePosixPath(path).parent.as_posix()
            if parent in {"", "."}:
                continue
            directories.append(parent)
        return tuple(dict.fromkeys(directories))

    def _file_hint_bonus(self, entry_path: str, clues: QueryClues) -> float:
        for hint in clues.file_hints:
            if self._path_matches_hint(entry_path, hint):
                return 0.55
        return 0.0

    def _line_hint_bonus(self, entry_path: str, ref: ChunkReference, clues: QueryClues) -> float:
        for hint, lines in clues.line_hints.items():
            if not self._path_matches_hint(entry_path, hint):
                continue
            for line in lines:
                if ref.start_line <= line <= ref.end_line:
                    return 0.45
        return 0.0

    @staticmethod
    def _path_matches_hint(entry_path: str, hint: str) -> bool:
        normalized_entry = entry_path.lower().replace("\\", "/")
        normalized_hint = hint.lower().replace("\\", "/")
        return (
            normalized_entry == normalized_hint
            or normalized_entry.endswith(normalized_hint)
            or Path(normalized_entry).name == Path(normalized_hint).name
        )

    def _explicit_path_rank(self, entry_path: str, profile: RetrievalProfile, clues: QueryClues) -> int | None:
        explicit_paths = (
            *profile.target_paths,
            *profile.reference_paths,
            *profile.output_paths,
            *clues.file_hints,
        )
        for index, candidate in enumerate(explicit_paths):
            if candidate and self._path_matches_hint(entry_path, candidate):
                return index
        return None

    def _historical_risk_score(self, entry_path: str) -> float:
        return float(self.learning_profile.module_risk_scores.get(entry_path, 0.0))

    def _regression_count(self, entry_path: str) -> int:
        regression_map = self.learning_profile.regression_flag_map
        if not regression_map:
            return 0
        for path, count in regression_map.items():
            if entry_path == path or entry_path.endswith(f"/{path}") or path.endswith(f"/{entry_path}"):
                return int(count)
        return 0

    def _task_profile_bonus(
        self,
        entry: IndexFileEntry,
        profile: RetrievalProfile,
        clues: QueryClues,
    ) -> float:
        path = entry.path
        explicit = any(self._path_matches_hint(path, hint) for hint in clues.file_hints)
        same_focus_directory = self._same_focus_directory(path, profile)
        related_test = self._looks_like_related_test(path, profile)
        target_related = path in profile.target_paths or path in profile.reference_paths or path in profile.output_paths
        recent = path in profile.recent_paths
        is_init_file = path.endswith("__init__.py")

        if profile.task_kind == "debug_fix":
            bonus = 0.0
            if target_related:
                bonus += 0.42
            if same_focus_directory and entry.category in {"source", "entry_point"}:
                bonus += 0.08
            if entry.category == "test" and related_test:
                bonus += 0.34
            if entry.category in {"log", "error_artifact", "source", "entry_point"}:
                bonus += 0.10
            if is_init_file and not target_related:
                bonus -= 0.16
            if (
                entry.category == "source"
                and same_focus_directory
                and not related_test
                and not target_related
                and not explicit
            ):
                bonus -= 0.08
            if entry.category in {"documentation", "config"} and not explicit and not target_related:
                bonus -= 0.18
            return bonus

        if profile.task_kind == "generate_module":
            bonus = 0.0
            if path in profile.reference_paths:
                bonus += 0.42
            if same_focus_directory:
                bonus += 0.16
            if entry.category == "test" and related_test:
                bonus += 0.32
            if entry.category == "source" and same_focus_directory:
                bonus += 0.10
            if is_init_file and not target_related:
                bonus -= 0.14
            if entry.category in {"documentation", "config"} and not explicit:
                bonus -= 0.12
            if (
                entry.category == "source"
                and profile.focus_directories
                and not same_focus_directory
                and path not in profile.reference_paths
            ):
                bonus -= 0.08
            return bonus

        if profile.task_kind == "review":
            bonus = 0.0
            if path in profile.priority_paths:
                bonus += 0.28
            if recent:
                bonus += 0.18
            if entry.category == "test" and (related_test or same_focus_directory):
                bonus += 0.16
            if entry.category in {"documentation", "config"} and not explicit:
                bonus -= 0.08
            return bonus

        if profile.task_kind == "general":
            lowered_keywords = [keyword.lower() for keyword in entry.keywords]
            if profile.intent == "function" and entry.category == "source":
                bonus = 0.0
                if any(token in clues.tokens for token in {"carga", "cargar", "load"}) and any(
                    "load" in keyword for keyword in lowered_keywords
                ):
                    bonus += 0.18
                if any(token in clues.tokens for token in {"entorno", "environment", "env"}) and any(
                    marker in keyword for keyword in lowered_keywords for marker in ("env", "setting")
                ):
                    bonus += 0.10
                if bonus:
                    return bonus
            if profile.intent == "function" and entry.category == "config" and not explicit:
                return -0.12
            if entry.category in {"documentation", "config"} and not explicit and profile.focus_directories:
                return -0.04
        return 0.0

    @staticmethod
    def _same_focus_directory(entry_path: str, profile: RetrievalProfile) -> bool:
        if not profile.focus_directories:
            return False
        parent = PurePosixPath(entry_path).parent.as_posix()
        return parent in profile.focus_directories

    @staticmethod
    def _looks_like_related_test(entry_path: str, profile: RetrievalProfile) -> bool:
        path = entry_path.replace("\\", "/")
        if not path.endswith(".py"):
            return False
        stems = {
            PurePosixPath(candidate).stem
            for candidate in [*profile.target_paths, *profile.reference_paths, *profile.output_paths]
            if candidate
        }
        if not stems:
            return False
        stem = PurePosixPath(path).stem
        normalized_stem = stem[5:] if stem.startswith("test_") else stem[:-5] if stem.endswith("_test") else stem
        if normalized_stem in stems:
            return True
        return any(f"/{candidate}/" in f"/{path}/" for candidate in profile.focus_directories if candidate)

    def _existing_related_tests(self, paths: tuple[str, ...]) -> tuple[str, ...]:
        existing = {entry.path for entry in self.snapshot.files if entry.category == "test"}
        resolved: list[str] = []
        for path in paths:
            stem = PurePosixPath(path).stem
            parent = PurePosixPath(path).parent.as_posix()
            candidates = [f"tests/test_{stem}.py", f"tests/{stem}_test.py"]
            if parent not in {"", "."}:
                candidates.extend([f"{parent}/test_{stem}.py", f"{parent}/{stem}_test.py"])
            for candidate in candidates:
                if candidate in existing and candidate not in resolved:
                    resolved.append(candidate)
        return tuple(resolved)

    @staticmethod
    def _exact_path_bonus(entry_path: str, clues: QueryClues, query: str) -> float:
        lowered_entry = entry_path.lower()
        stem = Path(lowered_entry).stem
        if any(RetrievalEngine._path_matches_hint(entry_path, hint) for hint in clues.file_hints):
            return 0.32
        if stem and stem in query.lower():
            return 0.12
        return 0.0

    @staticmethod
    def _dependency_bonus(entry: IndexFileEntry, clues: QueryClues) -> float:
        if not entry.dependencies:
            return 0.0
        matches = sum(1 for dep in entry.dependencies[:8] if dep.lower() in clues.tokens)
        return min(0.12, matches * 0.04)

    @staticmethod
    def _priority_bonus(entry_path: str, priority_paths: tuple[str, ...]) -> float:
        if not priority_paths:
            return 0.0
        for index, candidate in enumerate(priority_paths):
            if entry_path == candidate or entry_path.endswith(f"/{candidate}"):
                return max(0.08, 0.18 - index * 0.03)
        return 0.0

    @staticmethod
    def _clip_chunk_content(content: str, rank: int) -> str:
        budget = CHUNK_CONTENT_BUDGETS[min(rank, len(CHUNK_CONTENT_BUDGETS) - 1)]
        if len(content) <= budget:
            return content
        head = max(250, budget // 2)
        tail = max(120, budget - head - 40)
        return f"{content[:head]}\n...\n{content[-tail:]}"
