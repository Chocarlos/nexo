"""Vistas filtradas por lista permitida del registro de herramientas para subagentes.

Implementa la barrera fisica del contrato C1 y de los puntos 2, 5 y 8 de T3.4:
- Exploradores (``READ_ONLY``): ven y pueden ejecutar UNICAMENTE herramientas de
  solo lectura del workspace permitidas explicitamente (``EXPLORER_ALLOWED_TOOLS``).
  Nunca ven ni pueden invocar escritura, ``multi_edit_file``, ``thread_*``,
  gestion de hooks, web tools, herramientas MCP ni delegacion anidada.
- Todo acceso de lectura queda acotado al workspace/scope del subagente y bloquea
  archivos sensibles/secretos fuera de alcance.
- Toda salida devuelta pasa por ``redact_sensitive_text``.
"""

from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nexo.execution_capabilities import capability_scope
from nexo.redaction import redact_sensitive_text
from nexo.risk_policy import ProjectRiskPolicy

if TYPE_CHECKING:
    from nexo.tools import ToolResult, ToolSpec

ACTIVE_SUBAGENT_DEPTH: ContextVar[int] = ContextVar("nexo_active_subagent_depth", default=0)

EXPLORER_ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "inspect_project",
        "refresh_inventory",
        "summarize_project",
        "detect_project_type",
        "list_dir",
        "read_file",
        "read_many_files",
        "search_repo",
        "search_files",
        "retrieve_context",
        "expand_dependencies",
        "read_related_tests",
        "goto_definition",
        "find_references",
        "workspace_symbols",
        "document_symbols",
        "preview_patch",
        "classify_patch_risk",
        "summarize_changes",
        "summarize_validation",
        "final_report",
        "read_tool_output",
        "grep_tool_output",
    }
)

IMPLEMENTER_STAGING_ALLOWED_TOOLS: frozenset[str] = EXPLORER_ALLOWED_TOOLS | frozenset(
    {
        "propose_patch",
        "write_file",
        "apply_file_diff",
        "run_tests",
        "run_relevant_tests",
    }
)

FORBIDDEN_EXPLORER_PREFIXES: tuple[str, ...] = ("thread_", "hooks_", "web_", "mcp_")
FORBIDDEN_SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        "delegate_subagents",
        "integrate_subagent_proposals",
        "apply_patch",
        "rollback_patch",
        "restore_patch",
        "repair_patch",
        "add_working_directory",
        "open_as_project",
        "multi_edit_file",
        "delete_path",
        "move_path",
        "rename_path",
        "run_command",
        "run_read_only_command",
        "run_full_test_suite",
        "list_roots",
    }
)

_CONTROL_ARG_KEYS: frozenset[str] = frozenset(
    {
        "approved",
        "_source",
        "_job_id",
        "_mission_id",
        "_workspace_lock_result",
        "_workspace_lock_required",
    }
)

_SINGLE_PATH_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "list_dir",
        "expand_dependencies",
        "goto_definition",
        "find_references",
        "document_symbols",
        "write_file",
        "apply_file_diff",
    }
)


def _normalize_rel(raw_path: str) -> str:
    return str(raw_path or "").replace("\\", "/").strip()


def _path_escapes_scope(path: str, scope: tuple[str, ...]) -> bool:
    norm = _normalize_rel(path)
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        return True
    if scope:
        return not any(norm == s.rstrip("/") or norm.startswith(s.rstrip("/") + "/") for s in scope)
    return False


def _blocked_tool_result(name: str, message: str, *, reason: str) -> ToolResult:
    from nexo.tools import ToolResult

    return ToolResult(name=name, status="blocked", output=message, blocked_reason=reason)


def is_secret_or_sensitive_target(
    raw_path: str,
    *,
    project_root: Path | None = None,
) -> bool:
    """True si la ruta apunta a secretos, credenciales o artefactos sensibles del repo."""
    norm = _normalize_rel(raw_path)
    if not norm:
        return False
    if ProjectRiskPolicy.is_sensitive_path(norm):
        return True
    if project_root is not None:
        try:
            root = project_root.resolve()
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = root / candidate
            resolved = candidate.resolve(strict=False)
            if resolved.is_relative_to(root):
                rel = resolved.relative_to(root).as_posix()
                if rel and ProjectRiskPolicy.is_sensitive_path(rel):
                    return True
        except OSError:
            return True
    return False


class ScopedToolRegistryView:
    """Vista filtrada por allowlist sobre ``AgentToolRegistry`` para subagentes."""

    def __init__(
        self,
        registry: Any,
        *,
        allowed_tools: frozenset[str] | tuple[str, ...] = EXPLORER_ALLOWED_TOOLS,
        read_only: bool = True,
        workspace_scope: tuple[str, ...] = (),
        allow_sensitive: bool = False,
        job_id: str = "",
        mission_id: str = "",
        staging_root: Path | None = None,
    ) -> None:
        self._registry = registry
        self._read_only = bool(read_only)
        base_allowed = frozenset(str(name) for name in allowed_tools)
        if self._read_only:
            base_allowed = base_allowed & EXPLORER_ALLOWED_TOOLS
        else:
            if staging_root is None:
                # Sin staging fisico aislado, ni siquiera un implementador ve herramientas de escritura directa.
                base_allowed = base_allowed & (EXPLORER_ALLOWED_TOOLS | frozenset({"propose_patch"}))
            else:
                base_allowed = base_allowed & IMPLEMENTER_STAGING_ALLOWED_TOOLS
        self._allowed_tools = frozenset(
            name
            for name in base_allowed
            if name not in FORBIDDEN_SUBAGENT_TOOLS and not name.startswith(FORBIDDEN_EXPLORER_PREFIXES)
        )
        self._workspace_scope = tuple(_normalize_rel(item) for item in workspace_scope if _normalize_rel(item))
        self._allow_sensitive = bool(allow_sensitive)
        self._job_id = str(job_id or "")
        self._mission_id = str(mission_id or "")
        self._staging_root = Path(staging_root).resolve() if staging_root is not None else None

    @property
    def project_context(self) -> Any:
        return getattr(self._registry, "project_context", None)

    @property
    def code_graph(self) -> Any:
        return getattr(self._registry, "code_graph", None)

    @property
    def filesystem_scope_resolver(self) -> Any:
        return getattr(self._registry, "filesystem_scope_resolver", None)

    @property
    def _project_root(self) -> Path | None:
        if self._staging_root is not None:
            return self._staging_root
        ctx = self.project_context
        profile = getattr(ctx, "profile", None)
        root = getattr(profile, "root_path", None)
        return Path(root).resolve() if root is not None else None

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        raw_specs = getattr(self._registry, "specs", ())
        visible_specs: list[ToolSpec] = []
        for spec in tuple(raw_specs):
            name = getattr(spec, "name", "")
            if self.tool_visible(name) and self._spec_permitted(spec):
                visible_specs.append(spec)
        return tuple(visible_specs)

    def public_specs(self) -> tuple[ToolSpec, ...]:
        return tuple(spec for spec in self.specs if getattr(spec, "http_exposed", True))

    def get(self, name: str) -> ToolSpec:
        if not self.tool_visible(name):
            raise KeyError(name)
        spec = self._registry.get(name)
        if not self._spec_permitted(spec):
            raise KeyError(name)
        return spec

    def tool_visible(self, name: str) -> bool:
        if name not in self._allowed_tools:
            return False
        if name in FORBIDDEN_SUBAGENT_TOOLS or name.startswith(FORBIDDEN_EXPLORER_PREFIXES):
            return False
        underlying = getattr(self._registry, "tool_visible", None)
        if callable(underlying) and not underlying(name):
            return False
        return True

    def _spec_permitted(self, spec: ToolSpec) -> bool:
        name = getattr(spec, "name", "")
        if not self.tool_visible(name):
            return False
        if getattr(spec, "audit_label", "").startswith("mcp_external:"):
            return False
        if self._read_only and (getattr(spec, "side_effects", False) or getattr(spec, "risk_class", "") != "READ_ONLY"):
            return False
        return True

    def _validate_target_path(self, raw_path: str, *, allow_dot: bool = False) -> str | None:
        norm = _normalize_rel(raw_path)
        if allow_dot and not self._workspace_scope and norm in {"", "."}:
            return None
        root = self._project_root
        if not norm:
            return "Ruta vacia no permitida."
        if ":" in norm or ".." in norm.split("/"):
            return "Ruta con traversal fuera de alcance."
        candidate = Path(raw_path)
        if candidate.is_absolute():
            if root is None:
                return "Ruta absoluta fuera de alcance."
            try:
                resolved = candidate.resolve(strict=False)
                if not resolved.is_relative_to(root):
                    return "Ruta absoluta fuera del proyecto."
                rel = resolved.relative_to(root).as_posix()
            except (OSError, ValueError):
                return "Ruta absoluta invalida."
        else:
            if root is not None:
                try:
                    resolved = (root / candidate).resolve(strict=False)
                    if not resolved.is_relative_to(root):
                        return "La ruta escapa del proyecto autorizado."
                    rel = resolved.relative_to(root).as_posix()
                except (OSError, ValueError):
                    return "Ruta invalida."
            else:
                rel = norm
        if self._workspace_scope and _path_escapes_scope(rel, self._workspace_scope):
            return f"Ruta fuera del workspace_scope del subagente: {rel}"
        if not self._allow_sensitive and is_secret_or_sensitive_target(rel, project_root=root):
            return f"Acceso bloqueado a archivo sensible o secreto fuera de alcance: {rel}"
        return None

    def _check_arguments(self, name: str, kwargs: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        clean = {
            key: value
            for key, value in kwargs.items()
            if isinstance(key, str) and not key.startswith("_") and key not in _CONTROL_ARG_KEYS
        }
        if name == "read_file":
            # El subagente nunca amplia lecturas fuera del root activo mediante workspace_only=False.
            clean["workspace_only"] = True
        if name in _SINGLE_PATH_TOOLS and "path" in clean:
            allow_dot = name == "list_dir"
            error = self._validate_target_path(str(clean.get("path", "")), allow_dot=allow_dot)
            if error:
                return error, clean
        elif name == "read_many_files":
            raw_paths = clean.get("paths")
            paths = list(raw_paths) if isinstance(raw_paths, (list, tuple)) else [str(raw_paths or "")]
            for item in paths:
                error = self._validate_target_path(str(item))
                if error:
                    return error, clean
        elif name in {"preview_patch", "classify_patch_risk"}:
            from nexo.patcher import PendingPatch

            patch = clean.get("pending_patch")
            if not isinstance(patch, PendingPatch) or any(self._validate_target_path(path) for path in patch.paths):
                return "Patch ajeno al alcance delegado.", clean
        elif name == "summarize_changes":
            paths = clean.get("paths")
            if not isinstance(paths, (list, tuple)) or any(self._validate_target_path(str(path)) for path in paths):
                return "Rutas fuera del alcance delegado.", clean
        elif name == "search_files":
            if self._workspace_scope and clean.get("search_id"):
                return "Los cursores de búsqueda del padre quedan fuera del alcance delegado.", clean
            raw_roots = clean.get("roots")
            if raw_roots is not None:
                roots = list(raw_roots) if isinstance(raw_roots, (list, tuple)) else [str(raw_roots)]
                for item in roots:
                    error = self._validate_target_path(str(item), allow_dot=True)
                    if error:
                        return error, clean
            elif self._workspace_scope:
                clean["roots"] = list(self._workspace_scope)
        return None, clean

    def _sanitize_result(self, name: str, result: ToolResult) -> ToolResult:
        from nexo.tools import ToolResult

        output = redact_sensitive_text(result.output)
        artifacts = dict(result.artifacts) if isinstance(result.artifacts, dict) else {}
        raw_results = artifacts.get("results")
        if name == "search_files" and isinstance(raw_results, list):
            root = self._project_root
            filtered = [
                entry
                for entry in raw_results
                if isinstance(entry, dict)
                and not is_secret_or_sensitive_target(str(entry.get("path", "")), project_root=root)
                and (
                    not self._workspace_scope
                    or not _path_escapes_scope(str(entry.get("path", "")), self._workspace_scope)
                )
            ]
            artifacts["results"] = filtered
            lines = [
                f"- {entry.get('path', '')} ({entry.get('matched_by', '')})" for entry in filtered if entry.get("path")
            ]
            output = redact_sensitive_text("\n".join(lines))
        raw_selected = artifacts.get("selected_paths")
        if name in {"search_repo", "retrieve_context"} and isinstance(raw_selected, list):
            if any(self._validate_target_path(str(path)) for path in raw_selected):
                return _blocked_tool_result(
                    name,
                    "La recuperación contiene contexto fuera del alcance delegado.",
                    reason="subagent_scope_or_secret_blocked",
                )
        raw_paths = artifacts.get("paths")
        if name == "read_related_tests" and isinstance(raw_paths, list):
            tests = [str(path) for path in raw_paths if not self._validate_target_path(str(path))]
            artifacts["paths"] = tests
            output = "\n".join(tests)
        return ToolResult(
            name=result.name,
            status=result.status,
            output=output,
            artifacts=artifacts,
            requires_approval=result.requires_approval,
            blocked_reason=result.blocked_reason,
        )

    def execute(self, name: str, **kwargs: object) -> ToolResult:
        if not self.tool_visible(name):
            return _blocked_tool_result(
                name,
                f"Herramienta no permitida para este subagente: {name}.",
                reason="tool_not_in_allowlist",
            )
        spec_getter = getattr(self._registry, "get", None)
        if callable(spec_getter):
            try:
                spec: Any = spec_getter(name)
            except KeyError:
                return _blocked_tool_result(name, "Herramienta desconocida.", reason="unknown_tool")
            if not self._spec_permitted(spec):
                return _blocked_tool_result(
                    name,
                    f"Herramienta bloqueada por perfil de subagente: {name}.",
                    reason="read_only_tool_required" if self._read_only else "tool_not_in_allowlist",
                )
        arg_error, clean_kwargs = self._check_arguments(name, dict(kwargs))
        if arg_error:
            return _blocked_tool_result(name, arg_error, reason="subagent_scope_or_secret_blocked")
        call_kwargs: dict[str, Any] = {
            **clean_kwargs,
            "_source": "subagent",
            "_job_id": self._job_id,
            "_mission_id": self._mission_id,
        }
        if not self._read_only and self._staging_root is not None and name in {"write_file", "apply_file_diff"}:
            # Dentro del staging aislado propio del subagente, se ejecuta contra el directorio temporal aislado.
            call_kwargs["approved"] = True
        if self._read_only:
            with capability_scope("explore"):
                result = self._registry.execute(name, **call_kwargs)
        else:
            result = self._registry.execute(name, **call_kwargs)
        return self._sanitize_result(name, result)
