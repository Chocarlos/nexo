"""Read, search and symbol navigation methods of the tool registry."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.context_items import ExtractionStatus
from nexo.event_bus import AgentEvent
from nexo.file_extraction import FileExtractionRegistry
from nexo.filesystem_scope import FilesystemLocation, FilesystemScopeResolver
from nexo.graph_navigation import GraphNavigator, NavLocation, as_int, render_locations
from nexo.input_validation import require_bool
from nexo.inventory import ProjectInventory
from nexo.live_file_search import FileSearchMode, LiveFileSearchService
from nexo.platform_volumes import PlatformVolumeProvider
from nexo.project_context import READ_MANY_PER_FILE_CHARS, ProjectContextManager, clamp_read_chars
from nexo.tool_read_window import (
    expand_py_end_line,
    format_truncation_footer,
    read_edit_snapshot,
    read_py_source,
    render_anchored_read,
    render_read_window,
    validate_read_window,
)
from nexo.tools_runtime_views import ToolResult

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.event_bus import EventBus


MAX_READ_MANY_FILES = 20


def _coerce_path_list(raw: str) -> list[str]:
    """Normaliza ``paths`` cuando un modelo serializa la lista como string.

    Acepta un array JSON escapado (``"[\"a.py\",\"b.py\"]"``) o una lista
    separada por comas; el resto de la validacion (tope, rutas) vive en las
    fences de siempre.
    """
    text = raw.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            return parsed
    return [segment.strip() for segment in text.split(",") if segment.strip()]


def _rel(project_context: ProjectContextManager, path: Path) -> str:
    try:
        return path.resolve().relative_to(project_context.profile.root_path).as_posix()
    except ValueError:
        return str(path)


def _redacted_audit_path(path: Path) -> str:
    try:
        path.resolve().relative_to(Path.home().resolve())
        return f"~/**/{path.name}"
    except ValueError:
        return f"<external>/**/{path.name}"


class ReadSearchTools:
    """Read, search and symbol navigation methods of the tool registry."""

    if TYPE_CHECKING:
        code_graph: CodeKnowledgeGraph | None
        event_bus: EventBus | None
        file_extraction_registry: FileExtractionRegistry
        filesystem_scope_resolver: FilesystemScopeResolver
        inventory: ProjectInventory
        live_file_search_service: LiveFileSearchService | None
        max_output_chars: int
        max_read_chars: int
        platform_volume_provider: PlatformVolumeProvider
        project_context: ProjectContextManager

        def retrieve_context(self, query: str, max_chunks: int = 6) -> ToolResult:
            raise NotImplementedError

    def _navigation_tool(self, name: str, query: Callable[[GraphNavigator], tuple[NavLocation, ...]]) -> ToolResult:
        graph = self.code_graph
        if graph is None or not graph.is_ready():
            return ToolResult(
                name,
                "failed",
                "El grafo de codigo aun no esta listo; usa search_repo/read_file como alternativa.",
                {"available": False},
                blocked_reason="graph_not_ready",
            )
        output, data = render_locations(name, query(GraphNavigator(graph, self.project_context.profile.root_path)))
        return ToolResult(name, "ok", output, {"available": True, **data})

    def goto_definition(self, path: str = "", line: object = 0, column: object = 1) -> ToolResult:
        return self._navigation_tool(
            "goto_definition",
            lambda nav: nav.goto_definition(str(path), as_int(line), as_int(column, 1)),
        )

    def find_references(
        self, symbol: str = "", path: str = "", line: object = 0, column: object = 0, limit: object = 25
    ) -> ToolResult:
        has_position = bool(path) and as_int(line) > 0
        return self._navigation_tool(
            "find_references",
            lambda nav: nav.find_references(
                str(path) if has_position else str(symbol or path),
                as_int(line) if has_position else 0,
                as_int(column) if has_position else 0,
                limit=as_int(limit, 25),
            ),
        )

    def workspace_symbols(self, query: str = "", limit: object = 25) -> ToolResult:
        return self._navigation_tool(
            "workspace_symbols", lambda nav: nav.workspace_symbols(str(query), as_int(limit, 25))
        )

    def document_symbols(self, path: str = "") -> ToolResult:
        return self._navigation_tool("document_symbols", lambda nav: nav.document_symbols(str(path)))

    def list_dir(self, path: str = "") -> ToolResult:
        resolved = self.filesystem_scope_resolver.resolve(path or ".")
        if resolved.location is FilesystemLocation.PROJECT:
            base, entries = self.project_context.list_entries(path or None)
            return ToolResult(
                "list_dir",
                "ok",
                "\n".join(entries),
                {
                    "path": _rel(self.project_context, base),
                    "entries": entries,
                    "scope": resolved.location.value,
                    "link_kind": resolved.link_kind,
                },
            )
        base = resolved.canonical_path
        if not base.exists():
            raise FileNotFoundError(f"No existe la ruta: {base}")
        if base.is_file():
            entries = [base.name]
        else:
            entries = []
            for entry in sorted(base.iterdir(), key=lambda item: (item.is_file(), item.name.casefold()))[:60]:
                marker = "[D]" if entry.is_dir() else "[F]"
                entries.append(f"{marker} {entry.name}")
        return ToolResult(
            "list_dir",
            "ok",
            "\n".join(entries),
            {
                "path": _rel(self.project_context, base),
                "entries": entries,
                "scope": resolved.location.value,
                "link_kind": resolved.link_kind,
            },
        )

    def list_roots(self, include_removable: bool = False, include_network: bool = False) -> ToolResult:
        volumes = self.platform_volume_provider.list_roots(
            include_removable=bool(include_removable),
            include_network=bool(include_network),
        )
        rendered = "\n".join(f"- {volume.path} [{volume.kind}]" for volume in volumes)
        return ToolResult(
            "list_roots",
            "ok",
            rendered,
            {"roots": [volume.to_dict() for volume in volumes]},
        )

    def read_file(
        self,
        path: str,
        max_chars: int | None = None,
        workspace_only: bool = False,
        start_line: int | None = None,
        end_line: int | None = None,
        anchors: bool = False,
    ) -> ToolResult:
        require_bool(anchors, field="anchors")
        if type(workspace_only) is not bool:
            raise ValueError("workspace_only debe ser booleano")
        validate_read_window(start_line, end_line)
        budget = self._clamp_read_chars(max_chars)
        required_root = self.project_context.profile.root_path.resolve() if workspace_only else None
        resolved = (
            self.filesystem_scope_resolver.resolve(path, cwd=required_root)
            if required_root is not None
            else self.filesystem_scope_resolver.resolve(path)
        )
        if required_root is not None and not resolved.canonical_path.is_relative_to(required_root):
            return ToolResult(
                "read_file",
                "blocked",
                "El archivo no pertenece al proyecto activo.",
                blocked_reason="workspace_read_required",
            )
        # Plus AST-aware: solo en .py, sobre la version fresca del archivo (el
        # propio loop puede haberlo editado) y sin bloquear la lectura si falla.
        py_source: str | None = None
        ast_note = ""
        if start_line is not None and end_line is not None and resolved.canonical_path.suffix.casefold() == ".py":
            py_source = read_py_source(resolved.canonical_path)
            if py_source is not None:
                end_line, ast_note = expand_py_end_line(py_source, start_line, end_line, budget)
        extraction = self.file_extraction_registry.extract(
            resolved.canonical_path,
            max_chars=budget,
            start_line=start_line,
            end_line=end_line,
        )
        if required_root is not None and not extraction.path.resolve().is_relative_to(required_root):
            return ToolResult(
                "read_file",
                "blocked",
                "El archivo cambio de proyecto durante la lectura.",
                blocked_reason="workspace_read_required",
            )
        rel = _rel(self.project_context, extraction.path)
        if extraction.sensitive_category and self.event_bus is not None:
            self.event_bus.emit(
                AgentEvent(
                    event_type="sensitive_file_read",
                    source="file_extraction",
                    payload={
                        "category": extraction.sensitive_category,
                        "result": "ok",
                        "path_redacted": _redacted_audit_path(extraction.path),
                    },
                    ephemeral_payload={"path": str(extraction.path.resolve())},
                    severity="warning",
                )
            )
        output = extraction.text
        if start_line is not None:
            output = render_read_window(extraction, ast_note=ast_note, py_source=py_source)
        elif extraction.extraction_status == ExtractionStatus.TRUNCATED.value and extraction.total_lines is not None:
            content = output.removesuffix("\n\n[contenido truncado]")
            last_line = content.count("\n") + (0 if not content or content.endswith("\n") else 1)
            output = f"{output}\n{format_truncation_footer(last_line, extraction.total_lines)}"
        if extraction.line_range_unsupported:
            output = f"{output}\n\n[start_line/end_line solo aplican a archivos de texto; se devolvio la extraccion completa]"
        if extraction.degraded_reason:
            output = f"{output}\n\n[{extraction.degraded_reason}]"
        anchor_artifacts: dict[str, object] = {}
        if anchors and extraction.extractor == "text" and not extraction.sensitive_category:
            snapshot = read_edit_snapshot(extraction.path)
            if snapshot is not None and (anchored := render_anchored_read(extraction, snapshot)) is not None:
                output = anchored
                anchor_artifacts["expected_sha256"] = snapshot.sha256
        return ToolResult(
            "read_file",
            "ok",
            output,
            {
                "path": rel,
                "absolute_path": str(extraction.path.resolve()),
                "chars": len(output),
                "scope": resolved.location.value,
                "link_kind": resolved.link_kind,
                "extractor": extraction.extractor,
                "mime_type": extraction.mime_type,
                "degraded": extraction.degraded,
                "sensitive_category": extraction.sensitive_category,
                "start_line": extraction.start_line,
                "end_line": extraction.end_line,
                "total_lines": extraction.total_lines,
                **anchor_artifacts,
            },
        )

    def read_many_files(self, paths: list[str] | tuple[str, ...] | str) -> ToolResult:
        # Defensa frente a modelos con decodificacion restringida que serializan
        # la lista como string JSON escapado o separada por comas.
        if isinstance(paths, str):
            paths = _coerce_path_list(paths)
        if len(paths) > MAX_READ_MANY_FILES:
            return ToolResult(
                "read_many_files",
                "blocked",
                f"read_many_files admite como maximo {MAX_READ_MANY_FILES} rutas.",
                blocked_reason="too_many_paths",
            )
        outputs: list[str] = []
        artifacts: dict[str, object] = {"paths": []}
        aggregate_limit = self.max_read_chars
        for path in paths:
            result = self.read_file(str(path), max_chars=min(self.max_read_chars, READ_MANY_PER_FILE_CHARS))
            artifacts["paths"].append(result.artifacts.get("path", path))  # type: ignore[index]
            outputs.append(f"## {result.artifacts.get('path', path)}\n{result.output}")
            if sum(len(item) for item in outputs) >= aggregate_limit:
                outputs.append("[lectura agregada truncada]")
                break
        output = "\n\n".join(outputs)
        if len(output) > aggregate_limit:
            output = f"{output[:aggregate_limit]}\n\n[lectura agregada truncada]"
        return ToolResult("read_many_files", "ok", output, artifacts)

    def _clamp_read_chars(self, value: object) -> int:
        return clamp_read_chars(value, default=self.max_read_chars, maximum=self.max_read_chars)

    def search_repo(self, query: str, max_chunks: int = 6) -> ToolResult:
        return self.retrieve_context(query=query, max_chunks=max_chunks)

    def search_files(
        self,
        query: str,
        mode: str = "auto",
        roots: list[str] | tuple[str, ...] | None = None,
        filters: dict[str, object] | None = None,
        search_id: str | None = None,
        max_results: int = 50,
        time_budget: float = 2.0,
        context: int | None = None,
        anchors: bool = False,
    ) -> ToolResult:
        service = self.live_file_search_service
        if service is None:
            return ToolResult(
                "search_files",
                "blocked",
                "La busqueda global requiere una ConversationScope persistente.",
                blocked_reason="conversation_scope_required",
            )
        response = service.search_files(
            query,
            mode=FileSearchMode(mode),
            roots=roots,
            filters=filters,
            search_id=search_id,
            max_results=max_results,
            time_budget=time_budget,
            context=context,
            anchors=anchors,
        )
        lines = [result.render() for result in response.results]
        return ToolResult(
            "search_files",
            "ok",
            "\n".join(lines),
            {
                "search_id": response.search_id,
                "results": [result.to_dict() for result in response.results],
                "completed": response.completed,
                "cancelled": response.cancelled,
                "cursor": response.cursor,
                "scanned_entries": response.scanned_entries,
                "roots_examined": [str(root) for root in response.roots_examined],
                "errors_by_root": response.errors_by_root,
                "mode_used": response.mode_used,
                "escalations": list(response.escalations),
                "progress": response.progress,
                "selected_result": response.selected_result.to_dict() if response.selected_result else None,
                "selection_explanation": response.selection_explanation,
            },
        )

    def expand_dependencies(self, path: str) -> ToolResult:
        snapshot = self.inventory.refresh()
        entry = snapshot.by_path().get(path.replace("\\", "/"))
        dependencies = list(getattr(entry, "dependencies", []) or []) if entry else []
        return ToolResult(
            "expand_dependencies", "ok", "\n".join(dependencies), {"path": path, "dependencies": dependencies}
        )

    def read_related_tests(self, path: str = "") -> ToolResult:
        snapshot = self.inventory.refresh()
        tests = [str(item) for item in snapshot.tests]
        if path:
            stem = Path(path).stem.lower().replace("test_", "")
            tests = [item for item in tests if stem and stem in Path(item).stem.lower()] or tests[:4]
        return ToolResult("read_related_tests", "ok", "\n".join(tests), {"paths": tests})
