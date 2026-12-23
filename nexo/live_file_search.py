from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

from nexo.conversation_paths import is_link_or_reparse_point
from nexo.conversation_scope import ConversationScopeStore
from nexo.file_extraction import FileExtractionRegistry
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.platform_volumes import PlatformVolumeProvider
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy
from nexo.storage import atomic_write_json
from nexo.tool_read_window import format_edit_digest, search_match_context

MAX_STORED_SEARCH_RESULTS = 5000
_MAX_CONTEXT_RESULTS = 16


class FileSearchMode(str, Enum):
    AUTO = "auto"
    NAME_PATH = "name_path"
    CONTENT = "content"
    EXHAUSTIVE = "exhaustive"


class _SearchState(TypedDict):
    schema_version: int
    search_id: str
    query: str
    query_digest: str
    requested_mode: str
    phase: str
    roots: list[str]
    queue: list[str]
    current_dir: str
    current_after: str
    filters: dict[str, object]
    results: list[dict[str, object]]
    scanned_entries: int
    roots_examined: list[str]
    errors_by_root: dict[str, str]
    escalations: list[str]


@dataclass(frozen=True)
class FileSearchFilters:
    extensions: tuple[str, ...] = ()
    min_size_bytes: int = 0
    max_size_bytes: int = 20 * 1024 * 1024
    include_hidden: bool = False

    @classmethod
    def from_value(cls, value: FileSearchFilters | dict[str, object] | None) -> FileSearchFilters:
        if isinstance(value, cls):
            return value
        payload = value if isinstance(value, dict) else {}
        raw_extensions = payload.get("extensions", ())
        extensions = (
            tuple(str(item).casefold() for item in raw_extensions if str(item).strip())
            if isinstance(raw_extensions, (list, tuple))
            else ()
        )
        return cls(
            extensions=extensions,
            min_size_bytes=max(0, _safe_int(payload.get("min_size_bytes"), 0)),
            max_size_bytes=max(0, _safe_int(payload.get("max_size_bytes"), 20 * 1024 * 1024)),
            include_hidden=bool(payload.get("include_hidden", False)),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "extensions": list(self.extensions),
            "min_size_bytes": self.min_size_bytes,
            "max_size_bytes": self.max_size_bytes,
            "include_hidden": self.include_hidden,
        }


@dataclass(frozen=True)
class FileSearchResult:
    path: Path
    score: float
    matched_by: str
    excerpt: str = ""
    root: Path | None = None
    explanation: str = ""
    context_details: dict[str, object] = field(default_factory=dict)

    def render(self) -> str:
        headline = f"- {self.path} ({self.matched_by}, score={self.score:.1f})"
        if not self.context_details:
            return headline
        detail = self.context_details
        extras = [headline]
        if "symbol" in detail:
            extras.append(f"Simbolo: {detail['symbol']}")
        if "expected_sha256" in detail:
            extras.append(format_edit_digest(str(detail["expected_sha256"])))
        extras.append(str(detail["context"]))
        return "\n".join(extras)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "score": self.score,
            "matched_by": self.matched_by,
            "excerpt": self.excerpt,
            "root": str(self.root) if self.root else "",
            "explanation": self.explanation,
            **self.context_details,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> FileSearchResult:
        root = str(payload.get("root", "") or "")
        return cls(
            path=Path(str(payload.get("path", ""))).resolve(),
            score=_safe_float(payload.get("score"), 0.0),
            matched_by=str(payload.get("matched_by", "") or ""),
            excerpt=str(payload.get("excerpt", "") or ""),
            root=Path(root).resolve() if root else None,
            explanation=str(payload.get("explanation", "") or ""),
        )


@dataclass(frozen=True)
class FileSearchResponse:
    search_id: str
    query: str
    mode_used: str
    results: tuple[FileSearchResult, ...]
    completed: bool
    cancelled: bool
    cursor: str | None
    scanned_entries: int
    roots_examined: tuple[Path, ...]
    errors_by_root: dict[str, str]
    escalations: tuple[str, ...]
    progress: dict[str, object] = field(default_factory=dict)
    selected_result: FileSearchResult | None = None
    selection_explanation: str = ""

    @property
    def partial(self) -> bool:
        return not self.completed and not self.cancelled


class LiveFileSearchService:
    def __init__(
        self,
        scope_resolver: FilesystemScopeResolver,
        scope_store: ConversationScopeStore,
        *,
        volume_provider: PlatformVolumeProvider | None = None,
        extraction_registry: FileExtractionRegistry | None = None,
    ) -> None:
        self.scope_resolver = scope_resolver
        self.scope_store = scope_store
        self.volume_provider = volume_provider or PlatformVolumeProvider()
        self.extraction_registry = extraction_registry or FileExtractionRegistry()
        self.searches_dir = (
            scope_store.conversation_dir(
                scope_resolver.conversation_scope.conversation_id
                if scope_resolver.conversation_scope is not None
                else "legacy"
            )
            / "searches"
        )
        self.searches_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._events: dict[str, threading.Event] = {}
        self._cancelled: set[str] = set()
        self._reconcile_active_searches()

    def search_files(
        self,
        query: str,
        *,
        mode: FileSearchMode | str = FileSearchMode.AUTO,
        roots: Sequence[Path | str] | None = None,
        filters: FileSearchFilters | dict[str, object] | None = None,
        search_id: str | None = None,
        max_results: int = 50,
        time_budget: float = 2.0,
        context: int | None = None,
        anchors: bool = False,
    ) -> FileSearchResponse:
        if context is not None and (type(context) is not int or not 0 <= context <= 10):
            raise ValueError("context debe ser un entero entre 0 y 10")
        if type(anchors) is not bool:
            raise ValueError("anchors debe ser booleano")
        normalized_query = " ".join(str(query or "").split())
        if not normalized_query:
            raise ValueError("query no puede estar vacio")
        normalized_mode = mode if isinstance(mode, FileSearchMode) else FileSearchMode(str(mode))
        normalized_filters = FileSearchFilters.from_value(filters)
        max_results = max(1, min(int(max_results), 1000))
        search_id = search_id or f"search_{uuid4().hex}"
        cursor_file = self._cursor_file(search_id)
        if cursor_file.exists():
            state = self._load_state(cursor_file)
            if state["query_digest"] != _query_digest(normalized_query):
                raise ValueError("El query no coincide con el cursor de busqueda")
            state["query"] = normalized_query
        else:
            selected_roots = self._select_roots(roots)
            state = self._new_state(
                search_id,
                normalized_query,
                normalized_mode,
                selected_roots,
                normalized_filters,
            )
        event = threading.Event()
        with self._lock:
            if search_id in self._events:
                raise RuntimeError(f"La busqueda '{search_id}' ya esta en curso")
            self._events[search_id] = event
            self._cancelled.discard(search_id)
        self._mark_active_search(search_id, active=True)
        deadline = time.monotonic() + max(0.01, float(time_budget))
        completed = False
        cancelled = False
        try:
            while True:
                if event.is_set():
                    with self._lock:
                        cancelled = search_id in self._cancelled
                    break
                if time.monotonic() >= deadline:
                    break
                if not state["queue"] and not state["current_dir"]:
                    next_phase = self._next_phase(state, max_results=max_results)
                    if next_phase is None:
                        completed = True
                        break
                    state["phase"] = next_phase
                    state["queue"] = list(state["roots"])
                    state["current_after"] = ""
                    state["escalations"].append(next_phase)
                self._scan_one_directory(state, event=event, deadline=deadline)
        finally:
            with self._lock:
                self._events.pop(search_id, None)
        if cancelled:
            self._delete_cursor(cursor_file)
            self._mark_active_search(search_id, active=False)
        elif completed:
            self._delete_cursor(cursor_file)
            self._mark_active_search(search_id, active=False)
        else:
            self._persist_state(cursor_file, state)
        results = tuple(
            sorted(
                (FileSearchResult.from_dict(item) for item in state["results"]),
                key=lambda item: (-item.score, str(item.path).casefold()),
            )[:max_results]
        )
        if not cancelled and (context is not None or anchors):
            # Re-read the bounded snapshot rather than retaining raw lines in a durable search cursor.
            results = tuple(
                replace(
                    item, context_details=search_match_context(item.path, normalized_query, context, anchors=anchors)
                )
                if index < _MAX_CONTEXT_RESULTS
                and item.matched_by in {"content", "exhaustive"}
                and not ProjectRiskPolicy.is_sensitive_path(item.path.as_posix())
                else item
                for index, item in enumerate(results)
            )
        selected, selection_explanation = _select_duplicate_result(results)
        return FileSearchResponse(
            search_id=search_id,
            query=normalized_query,
            mode_used=str(state["phase"]),
            results=results,
            completed=completed,
            cancelled=cancelled,
            cursor=None if completed or cancelled else search_id,
            scanned_entries=int(state["scanned_entries"]),
            roots_examined=tuple(Path(item) for item in state["roots_examined"]),
            errors_by_root=dict(state["errors_by_root"]),
            escalations=tuple(state["escalations"]),
            progress={
                "phase": str(state["phase"]),
                "scanned_entries": int(state["scanned_entries"]),
                "pending_directories": len(state["queue"]) + (1 if state["current_dir"] else 0),
                "roots_examined": len(state["roots_examined"]),
                "completed": completed,
                "cancelled": cancelled,
            },
            selected_result=selected,
            selection_explanation=selection_explanation,
        )

    def pause(self, search_id: str) -> bool:
        with self._lock:
            event = self._events.get(search_id)
        if event is None:
            return self._cursor_file(search_id).exists()
        event.set()
        return True

    def cancel(self, search_id: str) -> bool:
        with self._lock:
            self._cancelled.add(search_id)
            event = self._events.get(search_id)
        existed = self._cursor_file(search_id).exists() or event is not None
        if event is not None:
            event.set()
        else:
            self._delete_cursor(self._cursor_file(search_id))
            self._mark_active_search(search_id, active=False)
        return existed

    def archive_conversation(self) -> int:
        """Elimina todo cursor al archivar la conversacion y detiene scans activos."""

        scope = self.scope_resolver.conversation_scope
        cursor_files = tuple(self.searches_dir.glob("*.json"))
        search_ids = {path.stem for path in cursor_files}
        if scope is not None:
            search_ids.update(scope.active_search_ids)
        with self._lock:
            search_ids.update(self._events)
            self._cancelled.update(search_ids)
            events = tuple(self._events.values())
        for event in events:
            event.set()
        for cursor_file in cursor_files:
            self._delete_cursor(cursor_file)
        if scope is not None:
            updated = self.scope_store.update(
                scope.conversation_id,
                lambda current: replace(current, active_search_ids=()),
            )
            self.scope_resolver.conversation_scope = updated
        return len(search_ids)

    def _reconcile_active_searches(self) -> None:
        scope = self.scope_resolver.conversation_scope
        if scope is None:
            return
        persisted = tuple(path.stem for path in self.searches_dir.glob("*.json") if path.is_file())
        normalized = tuple(dict.fromkeys(persisted))
        if normalized == scope.active_search_ids:
            return
        updated = self.scope_store.update(
            scope.conversation_id,
            lambda current: replace(current, active_search_ids=normalized),
        )
        self.scope_resolver.conversation_scope = updated

    def _scan_one_directory(
        self,
        state: _SearchState,
        *,
        event: threading.Event,
        deadline: float,
    ) -> None:
        queue = deque(state["queue"])
        current_raw = str(state["current_dir"] or "")
        if not current_raw:
            if not queue:
                return
            current_raw = queue.popleft()
            state["current_dir"] = current_raw
            state["current_after"] = ""
        state["queue"] = list(queue)
        current = Path(current_raw)
        root = _owning_root(current, tuple(Path(item) for item in state["roots"]))
        if str(root) not in state["roots_examined"]:
            state["roots_examined"].append(str(root))
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name.casefold())
        except OSError as exc:
            state["errors_by_root"][str(root)] = f"{type(exc).__name__}: {exc}"
            state["current_dir"] = ""
            state["current_after"] = ""
            return
        after = str(state["current_after"] or "")
        filters = FileSearchFilters.from_value(state["filters"])
        processed_entry = False
        for entry in entries:
            if after and entry.name.casefold() <= after.casefold():
                continue
            if event.is_set() or (processed_entry and time.monotonic() >= deadline):
                return
            state["current_after"] = entry.name
            state["scanned_entries"] += 1
            processed_entry = True
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                if (filters.include_hidden or not entry.name.startswith(".")) and not _crosses_filesystem_boundary(
                    path, root
                ):
                    state["queue"].append(str(path))
                continue
            if (
                not entry.is_file(follow_symlinks=False)
                or is_link_or_reparse_point(path)
                or not _matches_filters(path, entry, filters)
            ):
                continue
            result = self._match_file(path, root=root, state=state)
            if result is not None:
                known = {str(item.get("path", "")) for item in state["results"]}
                if str(result.path) not in known and len(state["results"]) < MAX_STORED_SEARCH_RESULTS:
                    state["results"].append(result.to_dict())
        state["current_dir"] = ""
        state["current_after"] = ""

    def _match_file(
        self,
        path: Path,
        *,
        root: Path,
        state: _SearchState,
    ) -> FileSearchResult | None:
        query = str(state["query"])
        query_folded = query.casefold()
        phase = str(state["phase"])
        path_folded = str(path).casefold()
        if phase == FileSearchMode.NAME_PATH.value:
            wildcard = query_folded in {"*", "*.*"}
            if not wildcard and query_folded not in path.name.casefold() and query_folded not in path_folded:
                return None
            score = 25.0 if wildcard else (100.0 if path.name.casefold() == query_folded else 75.0)
            if not wildcard and query_folded in path.name.casefold():
                score += 15.0
            return FileSearchResult(
                path=path.resolve(),
                root=root,
                score=score + self._scope_bonus(path),
                matched_by="name_path",
                explanation=(
                    "Archivo enumerado por busqueda comodin y cercania al contexto activo."
                    if wildcard
                    else "Coincidencia por nombre/ruta y cercania al contexto activo."
                ),
            )
        try:
            extraction = self.extraction_registry.extract(
                path,
                max_chars=200_000 if phase == FileSearchMode.EXHAUSTIVE.value else 60_000,
            )
        except (OSError, UnicodeError, ValueError):
            return None
        content_folded = extraction.text.casefold()
        if query_folded not in content_folded:
            return None
        offset = content_folded.find(query_folded)
        start = max(0, offset - 100)
        end = min(len(extraction.text), offset + len(query) + 180)
        excerpt = redact_sensitive_text(extraction.text[start:end].replace("\n", " "))
        return FileSearchResult(
            path=path.resolve(),
            root=root,
            score=60.0 + self._scope_bonus(path),
            matched_by="content" if phase != FileSearchMode.EXHAUSTIVE.value else "exhaustive",
            excerpt=excerpt,
            explanation="Coincidencia de contenido; se priorizo el contexto de carpetas activas.",
        )

    def _scope_bonus(self, path: Path) -> float:
        resolved = self.scope_resolver.resolve(path)
        return {
            "project": 20.0,
            "primary": 18.0,
            "additional": 10.0,
            "scratch": 0.0,
            "external": 0.0,
        }[resolved.location.value]

    @staticmethod
    def _next_phase(state: _SearchState, *, max_results: int) -> str | None:
        requested = str(state["requested_mode"])
        phase = str(state["phase"])
        enough = len(state["results"]) >= min(5, max_results)
        if requested != FileSearchMode.AUTO.value:
            return None
        if enough:
            return None
        if phase == FileSearchMode.NAME_PATH.value:
            return FileSearchMode.CONTENT.value
        if phase == FileSearchMode.CONTENT.value:
            return FileSearchMode.EXHAUSTIVE.value
        return None

    def _select_roots(self, roots: Sequence[Path | str] | None) -> tuple[Path, ...]:
        if roots:
            selected = tuple(Path(root).expanduser().resolve() for root in roots)
        else:
            selected = tuple(
                volume.path.resolve()
                for volume in self.volume_provider.list_roots()
                if volume.available and volume.kind == "fixed"
            )
        if not selected:
            raise ValueError("No hay raices disponibles para buscar")
        return tuple(dict.fromkeys(selected))

    @staticmethod
    def _new_state(
        search_id: str,
        query: str,
        mode: FileSearchMode,
        roots: tuple[Path, ...],
        filters: FileSearchFilters,
    ) -> _SearchState:
        phase = FileSearchMode.NAME_PATH if mode is FileSearchMode.AUTO else mode
        return {
            "schema_version": 2,
            "search_id": search_id,
            "query": query,
            "query_digest": _query_digest(query),
            "requested_mode": mode.value,
            "phase": phase.value,
            "roots": [str(root) for root in roots],
            "queue": [str(root) for root in roots],
            "current_dir": "",
            "current_after": "",
            "filters": filters.to_dict(),
            "results": [],
            "scanned_entries": 0,
            "roots_examined": [],
            "errors_by_root": {},
            "escalations": [],
        }

    @staticmethod
    def _load_state(path: Path) -> _SearchState:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or _safe_int(payload.get("schema_version"), 0) not in {1, 2}:
            raise ValueError("Cursor de busqueda invalido")
        if not str(payload.get("query_digest", "") or ""):
            payload["query_digest"] = _query_digest(str(payload.get("query", "") or ""))
        return cast(_SearchState, payload)

    @staticmethod
    def _persist_state(path: Path, state: _SearchState) -> None:
        payload = dict(state)
        payload["schema_version"] = 2
        payload["query_digest"] = _query_digest(str(state["query"]))
        payload["query"] = redact_sensitive_text(state["query"])
        atomic_write_json(path, payload, retries=3)

    def _mark_active_search(self, search_id: str, *, active: bool) -> None:
        scope = self.scope_resolver.conversation_scope
        if scope is None:
            return
        updated = self.scope_store.update(
            scope.conversation_id,
            lambda current: (
                current.with_active_search(search_id) if active else current.without_active_search(search_id)
            ),
        )
        self.scope_resolver.conversation_scope = updated

    def _cursor_file(self, search_id: str) -> Path:
        safe_id = str(search_id or "").strip()
        if not safe_id or any(
            character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in safe_id
        ):
            raise ValueError("search_id invalido")
        return self.searches_dir / f"{safe_id}.json"

    @staticmethod
    def _delete_cursor(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _matches_filters(path: Path, entry: os.DirEntry[str], filters: FileSearchFilters) -> bool:
    if not filters.include_hidden and entry.name.startswith("."):
        return False
    if filters.extensions and path.suffix.casefold() not in filters.extensions:
        return False
    try:
        size = entry.stat(follow_symlinks=False).st_size
    except OSError:
        return False
    return filters.min_size_bytes <= size <= filters.max_size_bytes


def _query_digest(query: str) -> str:
    return hashlib.sha256(str(query).encode("utf-8")).hexdigest()


def _crosses_filesystem_boundary(path: Path, root: Path) -> bool:
    if path.resolve(strict=False) == root.resolve(strict=False):
        return False
    try:
        if is_link_or_reparse_point(path):
            return True
        return os.path.ismount(path)
    except OSError:
        return True


def _owning_root(path: Path, roots: tuple[Path, ...]) -> Path:
    matches: list[Path] = []
    for root in roots:
        try:
            path.resolve().relative_to(root.resolve())
            matches.append(root)
        except ValueError:
            continue
    return max(matches, key=lambda item: len(item.parts)) if matches else path


def _select_duplicate_result(
    results: tuple[FileSearchResult, ...],
) -> tuple[FileSearchResult | None, str]:
    if not results:
        return None, ""
    selected = results[0]
    duplicates = [item for item in results if item.path.name.casefold() == selected.path.name.casefold()]
    if len(duplicates) <= 1:
        return selected, "Seleccionado por mayor relevancia contextual."
    return (
        selected,
        f"Habia {len(duplicates)} resultados con el mismo nombre; se eligio {selected.path} por mayor puntuacion contextual.",
    )


def _safe_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _safe_float(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
