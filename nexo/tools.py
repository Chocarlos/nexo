from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING

from nexo.action_contracts import ActionKind, normalize_action_kind
from nexo.command_execution import RunCommandService
from nexo.execution_isolation import known_isolation
from nexo.file_extraction import FileExtractionRegistry
from nexo.file_mutation import FileMutationService, MutationOwner
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.live_file_search import LiveFileSearchService
from nexo.patcher import PatchSnapshot, RepoPatcher
from nexo.platform_volumes import PlatformVolumeProvider
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.redaction import redact_sensitive_text
from nexo.retrieval import RetrievalEngine
from nexo.scope_degradation import make_scope_degradation_notifier
from nexo.shell_runner import SafeShellRunner, as_agent_origin
from nexo.tool_approvals import ToolApprovalBroker
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tool_observation_hints import apply_observation_hints
from nexo.tool_web_specs import web_tool_specs
from nexo.tools_read_search import MAX_READ_MANY_FILES as MAX_READ_MANY_FILES
from nexo.tools_read_search import ReadSearchTools
from nexo.tools_read_search import _coerce_path_list as _coerce_path_list
from nexo.tools_read_search import _redacted_audit_path as _redacted_audit_path
from nexo.tools_read_search import _rel as _rel
from nexo.tools_runtime_views import RuntimeViewTools
from nexo.tools_runtime_views import ToolResult as ToolResult
from nexo.tools_write_patch import PROJECT_OPEN_REFUSED_PREFIX as PROJECT_OPEN_REFUSED_PREFIX
from nexo.tools_write_patch import WritePatchTools
from nexo.tools_write_patch import _mutation_tool_result as _mutation_tool_result
from nexo.tools_write_patch import _safe_auto_patch_allowed as _safe_auto_patch_allowed
from nexo.tools_write_patch import _verification_artifact as _verification_artifact
from nexo.turn_edit_memory import TurnEditTracker
from nexo.turn_observations import observation_tool_specs
from nexo.turn_todos import turn_todo_spec
from nexo.web_tools import WEB_TOOLS
from nexo.workspace_locks import WorkspaceLockManager

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.conversation_scope import ConversationScopeStore
    from nexo.embeddings import LocalEmbeddingStore
    from nexo.operational_memory import OperationalMemory
    from nexo.tool_web_specs import WebToolsService

ToolHandler = Callable[..., "ToolResult"]
# Prefijo con el que el callback de apertura de proyecto informa un rechazo (ruta invalida o limite C3).
LEGACY_TOOL_EQUIVALENTS: dict[str, dict[str, str]] = {
    "/open": {
        "capability": "leer archivo/carpeta",
        "tool": "read_file, list_dir",
        "status": "dev_only",
        "action_kind": "read_file",
    },
    "/list": {"capability": "listar carpeta", "tool": "list_dir", "status": "dev_only", "action_kind": "list_dir"},
    "/tail": {
        "capability": "leer fragmento de archivo",
        "tool": "read_file",
        "status": "dev_only",
        "action_kind": "read_file",
    },
    "/where": {
        "capability": "busqueda/retrieval",
        "tool": "retrieve_context, search_repo",
        "status": "dev_only",
        "action_kind": "retrieve_context",
    },
    "/run": {
        "capability": "ejecucion segura",
        "tool": "run_tests, run_read_only_command",
        "status": "dev_only",
        "action_kind": "run_tests",
    },
    "/patch": {
        "capability": "previsualizar patch",
        "tool": "preview_patch",
        "status": "dev_only",
        "action_kind": "preview_patch",
    },
    "/apply": {
        "capability": "aplicar patch",
        "tool": "apply_patch",
        "status": "dev_only",
        "action_kind": "apply_patch",
    },
    "/repair": {
        "capability": "reparar patch",
        "tool": "repair_patch",
        "status": "dev_only",
        "action_kind": "repair_patch",
    },
    "/tick": {"capability": "avanzar runtime", "tool": "MissionController.run/continue", "status": "dev_only"},
    "/generate": {
        "capability": "generar codigo",
        "tool": "IntentClassifier + MissionController",
        "status": "dev_only",
        "action_kind": "propose_patch",
    },
    "/mode": {
        "capability": "seleccionar modo",
        "tool": "IntentClassifier/effective_mode",
        "status": "dev_only",
        "action_kind": "final_report",
    },
    "/analyze-deep": {
        "capability": "analisis profundo",
        "tool": "MissionController + retrieval",
        "status": "dev_only",
        "action_kind": "retrieve_context",
    },
    "/inventory": {
        "capability": "inventario",
        "tool": "inspect_project, refresh_inventory",
        "status": "dev_only",
        "action_kind": "inspect_project",
    },
    "/refresh-index": {"capability": "refrescar indice", "tool": "refresh_inventory", "status": "dev_only"},
    "/project": {"capability": "estado de proyecto", "tool": "/status compacto", "status": "merged"},
    "/task": {"capability": "estado de tarea", "tool": "/status compacto", "status": "merged"},
    "/jobs": {"capability": "estado de jobs", "tool": "/status compacto", "status": "merged"},
    "/job": {"capability": "detalle de job", "tool": "/status compacto", "status": "merged"},
    "/failures": {"capability": "fallos recientes", "tool": "/status compacto", "status": "merged"},
    "/doctor": {"capability": "diagnostico tecnico", "tool": "/doctor", "status": "public"},
    "/status": {"capability": "estado actual", "tool": "/status", "status": "public"},
    "/model": {"capability": "seleccion y diagnostico de modelos", "tool": "/model", "status": "public"},
    "/cancel": {"capability": "cancelacion", "tool": "/cancel", "status": "public"},
    "/approve": {"capability": "aprobacion sensible", "tool": "/approve", "status": "public"},
    "/effort": {"capability": "razonamiento", "tool": "/effort", "status": "public"},
    "/help": {"capability": "guia minima", "tool": "/help", "status": "public"},
}


def legacy_action_kind(command: str) -> str:
    entry = LEGACY_TOOL_EQUIVALENTS.get(command)
    if not entry:
        raise KeyError(command)
    return normalize_action_kind(entry.get("action_kind") or entry.get("tool", "").split(",", 1)[0].strip())


@dataclass(frozen=True)
class ToolSpec:
    """Formal contract for an internal tool.

    Every tool declares its risk, schemas, side effects, timeout, redaction
    policy, the execution modes it is allowed in, whether its output must be
    re-validated, and the audit event type it emits. These fields let the
    runtime gate, redact and trace each tool call uniformly.
    """

    name: str
    description: str
    risk_class: str
    input_schema: dict[str, object] = field(default_factory=dict)
    output_schema: dict[str, object] = field(default_factory=dict)
    handler: ToolHandler | None = None
    requires_approval: bool = False
    auto_allowed: bool = True
    audit_label: str = ""
    side_effects: bool = False
    timeout_seconds: int = 60
    redaction_policy: str = "default"  # default | strict | none
    allowed_in_modes: tuple[str, ...] = ("ANY",)
    post_execution_validation: bool = False
    audit_event_type: str = ""
    # Si es False, la tool es interna del agente y NO se puede invocar por las
    # superficies externas (HTTP /tools/<name>/run, adaptador MCP). Las internas
    # siguen disponibles para misiones autonomas dentro del proceso.
    http_exposed: bool = True
    # Descripciones por parametro (clave sin sufijo "?") que el compilador de
    # schemas adjunta a cada propiedad del JSON Schema anunciado al modelo.
    param_descriptions: dict[str, str] = field(default_factory=dict)

    def allowed_in(self, mode: str) -> bool:
        if "ANY" in self.allowed_in_modes:
            return True
        return str(mode or "").upper() in {m.upper() for m in self.allowed_in_modes}

    def contract(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "risk_class": self.risk_class,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "requires_approval": self.requires_approval,
            "auto_allowed": self.auto_allowed,
            "side_effects": self.side_effects,
            "timeout_seconds": self.timeout_seconds,
            "redaction_policy": self.redaction_policy,
            "allowed_in_modes": list(self.allowed_in_modes),
            "post_execution_validation": self.post_execution_validation,
            "audit_event_type": self.audit_event_type or f"tool.{self.name}",
            "http_exposed": self.http_exposed,
            "param_descriptions": dict(self.param_descriptions),
        }


# GAP-NEXO-007: superficies de invocacion EXTERNAS (no callers internos
# confiables). Una tool con efectos secundarios invocada desde una de estas
# fuentes debe portar senal de aprobacion (`approved=True`, inyectada por la
# superficie SOLO tras decidir la politica/broker). El servidor fija `_source`
# del lado servidor (sobreescribe cualquier valor del cliente), por lo que no es
# spoofeable desde el payload.
EXTERNAL_TOOL_SOURCES = frozenset({"http", "mcp", "composer", "remote", "subagent"})
WORKSPACE_FENCED_TOOLS = frozenset(
    {"write_file", "apply_file_diff", "multi_edit_file", "move_path", "rename_path", "delete_path"}
)
CENTRAL_PERMISSION_TOOLS = frozenset(
    {
        "write_file",
        "apply_file_diff",
        "multi_edit_file",
        "move_path",
        "rename_path",
        "delete_path",
        "run_command",
        "run_tests",
        "run_relevant_tests",
        "run_full_test_suite",
        "run_read_only_command",
        "add_working_directory",
        "open_as_project",
        "apply_patch",
        "rollback_patch",
        "restore_patch",
    }
)


def _safe_exception_reason(exc: Exception) -> str:
    return redact_sensitive_text(str(exc), 600)


class AgentToolRegistry(ReadSearchTools, WritePatchTools, RuntimeViewTools):
    """Internal tool layer used by autonomous missions, not a user command surface."""

    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        inventory: ProjectInventory,
        patcher: RepoPatcher,
        shell_runner: SafeShellRunner,
        verifier: PostPatchVerifier | None = None,
        tool_evidence_ledger: ToolEvidenceLedger | None = None,
        embedding_store: LocalEmbeddingStore | None = None,
        event_bus=None,
        filesystem_scope_resolver: FilesystemScopeResolver | None = None,
        file_extraction_registry: FileExtractionRegistry | None = None,
        conversation_scope_store: ConversationScopeStore | None = None,
        platform_volume_provider: PlatformVolumeProvider | None = None,
        live_file_search_service: LiveFileSearchService | None = None,
        file_mutation_service: FileMutationService | None = None,
        workspace_locks: WorkspaceLockManager | None = None,
        run_command_service: RunCommandService | None = None,
        tool_approval_broker: ToolApprovalBroker | None = None,
        add_working_directory_callback: Callable[[Path], str] | None = None,
        open_as_project_callback: Callable[[Path], str] | None = None,
        max_read_chars: int = 6000,
        max_output_chars: int = 4000,
        risk_profile: str = "safe_auto",
        code_graph: CodeKnowledgeGraph | None = None,
        operational_memory: OperationalMemory | None = None,
        web_tools: WebToolsService | None = None,
    ) -> None:
        self.project_context = project_context
        # Web tools gobernadas (tool_web_specs): None = no disponibles en este registry.
        self.web_tools = web_tools
        # Ola E: indice para goto_definition/find_references/workspace_symbols/document_symbols.
        self.code_graph = code_graph
        # Pistas de observacion (tool_observation_hints): fallos previos por archivo y
        # el estado acotado con el que el chat alimenta esa memoria (turn_edit_memory).
        self.operational_memory = operational_memory
        self.turn_edit_tracker = TurnEditTracker()
        self.inventory = inventory
        self.patcher = patcher
        self.shell_runner = shell_runner
        # Gobierna el auto-aplicado de patches 'confirm' (ver _safe_auto_patch_allowed):
        # solo developer/full_auto_dev auto-aplican; el resto pausa para aprobacion.
        self._risk_profile = str(risk_profile or "safe_auto").strip().lower()
        self.verifier = verifier
        self.tool_evidence_ledger = tool_evidence_ledger
        # Inyectado para que retrieve_context use ranking semántico (M1).
        self.embedding_store = embedding_store
        self.event_bus = event_bus
        self.filesystem_scope_resolver = filesystem_scope_resolver or FilesystemScopeResolver(project_context)
        self.file_extraction_registry = file_extraction_registry or FileExtractionRegistry()
        self.conversation_scope_store = conversation_scope_store
        # El resolver relee el scope persistido en cada decision: la copia en memoria
        # nunca es autoridad frente a revocaciones hechas desde otra superficie.
        self.filesystem_scope_resolver.attach_scope_store(conversation_scope_store)
        if event_bus is not None:
            # NEXO-2a4.35: si el scope persistido desaparece, el degradado a ask se avisa.
            self.filesystem_scope_resolver.attach_degradation_notifier(make_scope_degradation_notifier(event_bus))
        self.platform_volume_provider = platform_volume_provider or PlatformVolumeProvider()
        self.workspace_locks = workspace_locks or WorkspaceLockManager.for_data_dir(project_context.profile.data_dir)
        self.file_mutation_service = file_mutation_service or FileMutationService(
            self.filesystem_scope_resolver, self.workspace_locks
        )
        if self.file_mutation_service.workspace_locks is None:
            self.file_mutation_service.workspace_locks = self.workspace_locks
        self.run_command_service = run_command_service or RunCommandService(
            self.filesystem_scope_resolver,
            max_output_chars=max_output_chars,
            # Informe #25 1.1/2.1: el servicio hereda el perfil de riesgo y el
            # estado de aislamiento del runner vigente, no del modo de permisos.
            risk_policy=getattr(shell_runner, "risk_policy", None),
            isolation=known_isolation(shell_runner),
        )
        self.tool_approval_broker = tool_approval_broker or ToolApprovalBroker()
        self.live_file_search_service = live_file_search_service
        if self.live_file_search_service is None and conversation_scope_store is not None:
            self.live_file_search_service = LiveFileSearchService(
                self.filesystem_scope_resolver,
                conversation_scope_store,
                volume_provider=self.platform_volume_provider,
                extraction_registry=self.file_extraction_registry,
            )
        self.add_working_directory_callback = add_working_directory_callback
        self.open_as_project_callback = open_as_project_callback
        self.max_read_chars = max_read_chars
        self.max_output_chars = max_output_chars
        self._last_snapshot: PatchSnapshot | None = None
        self._specs = self._build_specs()

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self._specs.values())

    def public_specs(self) -> tuple[ToolSpec, ...]:
        """Specs visibles en discovery publico (HTTP/MCP): excluye tools internas
        (``http_exposed=False``, p.ej. repair_patch). El discovery no debe filtrar
        solo en la invocacion; tampoco debe anunciar tools no invocables (GAP-NEXO-007)."""
        return tuple(spec for spec in self._specs.values() if spec.http_exposed)

    def get(self, name: str) -> ToolSpec:
        return self._specs[name]

    def tool_visible(self, name: str) -> bool:
        """Si el modelo ve la tool en este momento. Las web tools solo existen para el modelo
        cuando el permiso de red de la conversacion (/web) las cubre y privacy_strict no manda."""
        if self.web_tools is not None:
            return self.web_tools.visible(name)
        return name not in WEB_TOOLS

    def execute(self, name: str, **kwargs: object) -> ToolResult:
        from nexo.conversation_bus import INTERCOM_WORK_TOOLS, current_intercom_binding
        from nexo.execution_capabilities import DENIAL_MESSAGE, effect_denial
        from nexo.tool_execution_fences import TRUSTED_TOOL_SOURCES, command_workspace_fence

        started_at = perf_counter()
        source = str(kwargs.pop("_source", "") or "unknown")
        job_id = str(kwargs.pop("_job_id", "") or "")
        mission_id = str(kwargs.pop("_mission_id", "") or "")
        lock_result = kwargs.pop("_workspace_lock_result", None)
        lock_required = kwargs.pop("_workspace_lock_required", False) is True
        spec = self._specs.get(name)
        if spec is None or spec.handler is None:
            result = ToolResult(name=name, status="blocked", blocked_reason="unknown_tool")
            self._record_evidence(
                name,
                kwargs,
                result,
                source=source,
                job_id=job_id,
                mission_id=mission_id,
                started_at=started_at,
            )
            return result
        # Intercom aplica el modo de lectura en el turno hijo, incluso al encolarlo.
        denied = "" if name in INTERCOM_WORK_TOOLS else effect_denial(name, side_effects=spec.side_effects)
        if denied:
            result = ToolResult(name, "blocked", DENIAL_MESSAGE, blocked_reason=denied)
            self._record_evidence(
                name, kwargs, result, source=source, job_id=job_id, mission_id=mission_id, started_at=started_at
            )
            return result
        # GAP-NEXO-007: backstop fail-closed central. Una tool con efectos
        # secundarios invocada por una superficie EXTERNA no puede ejecutarse sin
        # aprobacion, AUNQUE la superficie omitiera su propio gate aguas arriba.
        # No replica la decision de politica (eso vive en el handler) para no
        # romper el auto-apply legitimo de callers internos confiables.
        if (
            spec.side_effects
            and source not in TRUSTED_TOOL_SOURCES
            and not (name in CENTRAL_PERMISSION_TOOLS and self.filesystem_scope_resolver.conversation_scope is not None)
            and not (name == "turn_todo" and source == "turn_tool_loop")
            and not (
                name in INTERCOM_WORK_TOOLS | {"thread_configure"}
                and source == "turn_tool_loop"
                and current_intercom_binding(self) is not None
            )
            and kwargs.get("approved") is not True
        ):
            result = ToolResult(
                name=name,
                status="blocked",
                blocked_reason="approval_required_external_surface",
                requires_approval=True,
            )
            self._record_evidence(
                name,
                kwargs,
                result,
                source=source,
                job_id=job_id,
                mission_id=mission_id,
                started_at=started_at,
            )
            return result
        handler_kwargs = dict(kwargs)
        if name in WORKSPACE_FENCED_TOOLS:
            # Solo el runtime de jobs es fuente fiable de owner/fence; una superficie
            # externa (MCP/HTTP) no puede suplantar un job pasando `_job_id`.
            trusted = source in TRUSTED_TOOL_SOURCES
            handler_kwargs["owner"] = MutationOwner(
                job_id=job_id if trusted else "",
                lock_result=lock_result if trusted else None,
                lock_required=lock_required if trusted else False,
            )
        # WIRING:P3
        from nexo.hooks import run_post_tool_hooks, run_pre_tool_hooks

        if (pre_hook := run_pre_tool_hooks(self, name, kwargs, source=source)) is not None:
            result = pre_hook
        else:
            try:
                with command_workspace_fence(
                    self, name, source=source, job_id=job_id, lock_result=lock_result, lock_required=lock_required
                ) as fence:
                    result = fence.failure if fence.failure is not None else spec.handler(**handler_kwargs)
                if fence.lost:
                    result = ToolResult(
                        name,
                        "blocked",
                        "El comando perdio el bloqueo del workspace; revisa sus efectos antes de reanudar.",
                        blocked_reason="workspace_lock_lost",
                    )
            except Exception as exc:
                result = ToolResult(name=name, status="failed", output="", blocked_reason=_safe_exception_reason(exc))
            result = run_post_tool_hooks(self, name, kwargs, result, source=source)
        self._record_evidence(
            name,
            kwargs,
            result,
            source=source,
            job_id=job_id,
            mission_id=mission_id,
            started_at=started_at,
        )
        # Pistas para el modelo (aviso de sintaxis, pies de impacto): despues de la
        # evidencia, que registra lo que hizo la tool y no el comentario del arnes.
        return apply_observation_hints(self, name, kwargs, result, source)

    def execute_action_kind(self, action_kind: ActionKind | str, **kwargs: object) -> ToolResult:
        from nexo.execution_capabilities import DENIAL_MESSAGE, effect_denial

        started_at = perf_counter()
        source = str(kwargs.pop("_source", "") or "agent_runtime")
        job_id = str(kwargs.pop("_job_id", "") or "")
        mission_id = str(kwargs.pop("_mission_id", "") or "")
        raw_kind = action_kind.value if isinstance(action_kind, ActionKind) else action_kind
        kind = ActionKind(normalize_action_kind(raw_kind))
        handler = ACTION_REGISTRY.get(kind)
        if handler is None:
            raise ValueError(f"ActionKind sin handler registrado: {kind.value}")
        try:
            denied = effect_denial(kind.value)
            result = (
                ToolResult(kind.value, "blocked", DENIAL_MESSAGE, blocked_reason=denied)
                if denied
                else handler(self, **kwargs)
            )
        except Exception as exc:
            result = ToolResult(name=kind.value, status="failed", output="", blocked_reason=_safe_exception_reason(exc))
        self._record_evidence(
            result.name,
            kwargs,
            result,
            source=source,
            job_id=job_id,
            mission_id=mission_id,
            started_at=started_at,
        )
        return result

    def _record_evidence(
        self,
        name: str,
        input_payload: dict[str, object],
        result: ToolResult,
        *,
        source: str,
        job_id: str,
        mission_id: str,
        started_at: float | None = None,
    ) -> None:
        if self.tool_evidence_ledger is None:
            return
        record = self.tool_evidence_ledger.record_tool_result(
            tool_name=name,
            action_type=name,
            input_payload=input_payload,
            result=result,
            workspace=self.project_context.profile.root_path,
            source=source,
            job_id=job_id,
            mission_id=mission_id,
            duration_ms=max(0, int((perf_counter() - started_at) * 1000)) if started_at is not None else None,
        )
        artifacts = dict(result.artifacts)
        artifacts.setdefault("tool_evidence_id", record.evidence_id)
        object.__setattr__(result, "artifacts", artifacts)

    def _build_specs(self) -> dict[str, ToolSpec]:
        read = ("ANY",)
        build_modes = ("DEBUG", "BUILD", "VALIDATE")
        write_modes = ("BUILD", "DEBUG")
        specs = [
            ToolSpec(
                "inspect_project",
                "Inspecciona el proyecto activo.",
                "READ_ONLY",
                handler=self.inspect_project,
                allowed_in_modes=read,
                audit_event_type="tool.inspect_project",
            ),
            ToolSpec(
                "refresh_inventory",
                "Actualiza el inventario local.",
                "READ_ONLY",
                handler=self.refresh_inventory,
                allowed_in_modes=read,
                side_effects=False,
            ),
            ToolSpec(
                "summarize_project",
                "Resume estructura del proyecto.",
                "READ_ONLY",
                handler=self.summarize_project,
                allowed_in_modes=read,
            ),
            ToolSpec(
                "detect_project_type",
                "Detecta tipo de proyecto.",
                "READ_ONLY",
                handler=self.detect_project_type,
                allowed_in_modes=read,
            ),
            ToolSpec(
                "list_dir",
                "Lista una carpeta dentro del proyecto.",
                "READ_ONLY",
                handler=self.list_dir,
                allowed_in_modes=read,
                input_schema={"path": "string"},
            ),
            ToolSpec(
                "list_roots",
                "Enumera discos y volumenes locales disponibles.",
                "READ_ONLY",
                handler=self.list_roots,
                allowed_in_modes=read,
                input_schema={"include_removable": "bool?", "include_network": "bool?"},
            ),
            ToolSpec(
                "read_file",
                "Lee y extrae texto/metadatos de un archivo local sin cambiar el proyecto.",
                "READ_ONLY",
                handler=self.read_file,
                allowed_in_modes=read,
                input_schema={
                    "path": "string",
                    "max_chars": "int?",
                    "workspace_only": "bool?",
                    "start_line": "int?",
                    "end_line": "int?",
                    "anchors": "bool?",
                },
                output_schema={"content": "string", "chars": "int"},
                redaction_policy="strict",
                param_descriptions={
                    "path": "Ruta del archivo dentro del proyecto.",
                    "max_chars": "Presupuesto de caracteres de la lectura.",
                    "workspace_only": "Restringe la lectura al workspace activo.",
                    "start_line": "Primera linea a leer (1-based, inclusiva); activa la numeracion de lineas.",
                    "end_line": "Ultima linea a leer (1-based, inclusiva); en .py puede expandirse hasta cerrar la funcion o clase.",
                },
            ),
            ToolSpec(
                "read_many_files",
                "Lee varios archivos locales sin cambiar el proyecto.",
                "READ_ONLY",
                handler=self.read_many_files,
                allowed_in_modes=read,
                input_schema={"paths": "list[string]"},
                redaction_policy="strict",
                param_descriptions={
                    "paths": "Lista de rutas dentro del proyecto (maximo 20).",
                },
            ),
            ToolSpec(
                "search_repo",
                "Busca contexto por inventario/RAG local.",
                "READ_ONLY",
                handler=self.search_repo,
                allowed_in_modes=read,
                input_schema={"query": "string", "max_chunks": "int?"},
            ),
            ToolSpec(
                "goto_definition",
                "Ubica la definicion del simbolo en (linea, columna) 1-based usando el grafo de codigo.",
                "READ_ONLY",
                handler=self.goto_definition,
                allowed_in_modes=read,
                input_schema={"path": "string", "line": "int", "column": "int?"},
                audit_event_type="tool.goto_definition",
                param_descriptions={
                    "path": "Archivo donde esta el uso del simbolo.",
                    "line": "Linea del uso (1-based).",
                    "column": "Columna del uso (1-based).",
                },
            ),
            ToolSpec(
                "find_references",
                "Lista quien llama, hereda o importa un simbolo segun el grafo de codigo (no es busqueda textual).",
                "READ_ONLY",
                handler=self.find_references,
                allowed_in_modes=read,
                input_schema={
                    "symbol": "string?",
                    "path": "string?",
                    "line": "int?",
                    "column": "int?",
                    "limit": "int?",
                },
                audit_event_type="tool.find_references",
                param_descriptions={
                    "symbol": "Nombre del simbolo a rastrear.",
                    "path": "Archivo donde vive el simbolo.",
                    "line": "Linea del simbolo (1-based).",
                },
            ),
            ToolSpec(
                "workspace_symbols",
                "Busca funciones, clases y metodos por nombre en todo el proyecto (Python y TS/JS).",
                "READ_ONLY",
                handler=self.workspace_symbols,
                allowed_in_modes=read,
                input_schema={"query": "string", "limit": "int?"},
                audit_event_type="tool.workspace_symbols",
                param_descriptions={
                    "query": "Nombre (o prefijo) del simbolo.",
                    "limit": "Maximo de resultados.",
                },
            ),
            ToolSpec(
                "document_symbols",
                "Lista los simbolos (funciones, clases, metodos) de un archivo segun el grafo de codigo.",
                "READ_ONLY",
                handler=self.document_symbols,
                allowed_in_modes=read,
                input_schema={"path": "string"},
                audit_event_type="tool.document_symbols",
                param_descriptions={
                    "path": "Archivo cuyos simbolos listar.",
                },
            ),
            ToolSpec(
                "search_files",
                "Busca archivos progresivamente sin cambiar el proyecto activo.",
                "READ_ONLY",
                handler=self.search_files,
                allowed_in_modes=read,
                input_schema={
                    "query": "string",
                    "mode": "auto|name_path|content|exhaustive?",
                    "roots": "list[string]?",
                    "filters": "object?",
                    "search_id": "string?",
                    "max_results": "int?",
                    "time_budget": "float?",
                    "context": "int?",
                    "anchors": "bool?",
                },
                param_descriptions={
                    "query": "Texto o nombre de archivo a buscar.",
                    "mode": "Estrategia de busqueda.",
                    "roots": "Carpetas donde buscar (rutas del proyecto).",
                    "time_budget": "Segundos disponibles para la busqueda.",
                },
            ),
            ToolSpec(
                "retrieve_context",
                "Recupera contexto local.",
                "READ_ONLY",
                handler=self.retrieve_context,
                allowed_in_modes=read,
                input_schema={"query": "string", "max_chunks": "int?"},
            ),
            ToolSpec(
                "expand_dependencies",
                "Expande dependencias conocidas.",
                "READ_ONLY",
                handler=self.expand_dependencies,
                allowed_in_modes=read,
                input_schema={"path": "string"},
            ),
            ToolSpec(
                "read_related_tests",
                "Ubica tests relacionados.",
                "READ_ONLY",
                handler=self.read_related_tests,
                allowed_in_modes=read,
            ),
            ToolSpec(
                "run_tests",
                "Ejecuta tests en sandbox controlado.",
                "SANDBOX",
                handler=self.run_tests,
                allowed_in_modes=build_modes,
                timeout_seconds=120,
                post_execution_validation=True,
                input_schema={"approved": "bool?", "paths": "list[string]?"},
                output_schema={"returncode": "int", "command": "string"},
                audit_event_type="tool.run_tests",
                param_descriptions={
                    "approved": "Solo tras aprobacion del host; el servidor la inyecta.",
                    "paths": "Tests concretos a ejecutar (rutas relativas del proyecto).",
                },
            ),
            ToolSpec(
                "run_relevant_tests",
                "Ejecuta tests relevantes.",
                "SANDBOX",
                handler=self.run_tests,
                allowed_in_modes=build_modes,
                timeout_seconds=120,
                post_execution_validation=True,
            ),
            ToolSpec(
                "run_full_test_suite",
                "Ejecuta suite completa.",
                "SANDBOX",
                handler=lambda approved=False: self.run_tests(approved=approved),
                allowed_in_modes=build_modes,
                timeout_seconds=600,
                post_execution_validation=True,
            ),
            ToolSpec(
                "run_read_only_command",
                "Ejecuta comando read-only permitido.",
                "READ_ONLY",
                handler=self.run_read_only_command,
                allowed_in_modes=read,
                input_schema={"command": "string", "approved": "bool?"},
                timeout_seconds=60,
            ),
            ToolSpec(
                "run_command",
                "Ejecuta un comando con preview, permisos y cancelacion de arbol.",
                "SHELL_BUILD_TOOL",
                handler=self.run_command,
                allowed_in_modes=build_modes,
                requires_approval=True,
                side_effects=True,
                input_schema={"command": "string|list[string]", "cwd": "string?", "approved": "bool?"},
            ),
            ToolSpec(
                "write_file",
                "Crea o edita un archivo segun PermissionModePolicy.",
                "FILE_WRITE",
                handler=self.write_file,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=True,
                input_schema={"path": "string", "content": "string", "approved": "bool?"},
            ),
            ToolSpec(
                "apply_file_diff",
                "Aplica un diff unificado validando el contenido actual.",
                "FILE_WRITE",
                handler=self.apply_file_diff,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=True,
                input_schema={"path": "string", "diff": "string", "approved": "bool?"},
                param_descriptions={
                    "path": "Archivo a modificar.",
                    "diff": "Diff unificado contra el contenido actual.",
                },
            ),
            ToolSpec(
                "multi_edit_file",
                "Edita un archivo UTF-8 en una transaccion. Usa el SHA-256 completo y bloques search/replace; "
                "occurrence (1-based) selecciona una coincidencia repetida.",
                "FILE_WRITE",
                handler=self.multi_edit_file,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=True,
                http_exposed=False,
                input_schema={"path": "string", "edits": "list[file_edit]", "expected_sha256": "sha256"},
            ),
            ToolSpec(
                "move_path",
                "Mueve un archivo o carpeta.",
                "FILE_WRITE",
                handler=self.move_path,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=True,
                input_schema={"source": "string", "destination": "string", "approved": "bool?"},
            ),
            ToolSpec(
                "rename_path",
                "Renombra un archivo o carpeta.",
                "FILE_WRITE",
                handler=self.rename_path,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=True,
                input_schema={"path": "string", "new_name": "string", "approved": "bool?"},
            ),
            ToolSpec(
                "delete_path",
                "Elimina un archivo o carpeta con aprobacion estricta salvo en Automatico.",
                "FILE_DELETE",
                handler=self.delete_path,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=True,
                input_schema={"path": "string", "approved": "bool?"},
            ),
            ToolSpec(
                "add_working_directory",
                "Anade una carpeta de trabajo sin convertirla en proyecto.",
                "FILE_WRITE",
                handler=self.add_working_directory,
                allowed_in_modes=read,
                requires_approval=True,
                side_effects=True,
                input_schema={"path": "string", "approved": "bool?"},
            ),
            ToolSpec(
                "open_as_project",
                "Abre explicitamente una carpeta como proyecto con RAG e instrucciones.",
                "FILE_WRITE",
                handler=self.open_as_project,
                allowed_in_modes=read,
                requires_approval=True,
                side_effects=True,
                input_schema={"path": "string", "approved": "bool?"},
            ),
            ToolSpec(
                "propose_patch",
                "Prepara PendingPatch.",
                "FILE_WRITE",
                handler=self.propose_patch,
                allowed_in_modes=write_modes,
                requires_approval=True,
                side_effects=False,
                audit_event_type="tool.propose_patch",
            ),
            ToolSpec(
                "preview_patch",
                "Muestra diff del patch.",
                "READ_ONLY",
                handler=self.preview_patch,
                allowed_in_modes=read,
            ),
            ToolSpec(
                "classify_patch_risk",
                "Clasifica riesgo del patch.",
                "READ_ONLY",
                handler=self.classify_patch_risk,
                allowed_in_modes=read,
            ),
            ToolSpec(
                "apply_patch",
                "Aplica patch seguro con snapshot/verificacion.",
                "FILE_WRITE",
                handler=self.apply_patch,
                allowed_in_modes=write_modes,
                requires_approval=True,
                auto_allowed=False,
                side_effects=True,
                post_execution_validation=True,
                timeout_seconds=120,
                audit_event_type="tool.apply_patch",
            ),
            ToolSpec(
                "rollback_patch",
                "Revierte ultimo snapshot.",
                "FILE_WRITE",
                handler=self.rollback_patch,
                allowed_in_modes=write_modes,
                requires_approval=True,
                auto_allowed=False,
                side_effects=True,
                audit_event_type="tool.rollback_patch",
            ),
            ToolSpec(
                "restore_patch",
                "Restaura un patch aplicado desde su snapshot persistido (gated, GAP-NEXO-004).",
                "FILE_WRITE",
                handler=self.restore_patch,
                allowed_in_modes=write_modes,
                requires_approval=True,
                auto_allowed=False,
                side_effects=True,
                audit_event_type="tool.restore_patch",
            ),
            ToolSpec(
                "repair_patch",
                "Punto interno para repair loop autonomo.",
                "FILE_WRITE",
                handler=self.repair_patch,
                allowed_in_modes=write_modes,
                side_effects=True,
                http_exposed=False,
            ),
            ToolSpec(
                "verify_patch",
                "Ejecuta verificacion post-patch.",
                "SANDBOX",
                handler=self.verify_patch,
                allowed_in_modes=build_modes,
                post_execution_validation=True,
                timeout_seconds=120,
            ),
            ToolSpec("summarize_changes", "Resume cambios.", "READ_ONLY", handler=self.summarize_changes),
            ToolSpec("summarize_validation", "Resume validacion.", "READ_ONLY", handler=self.summarize_validation),
            ToolSpec(
                "final_report",
                "Prepara reporte final.",
                "READ_ONLY",
                handler=self.final_report,
                allowed_in_modes=read,
                redaction_policy="strict",
                audit_event_type="tool.final_report",
            ),
        ]
        specs.extend(observation_tool_specs())
        specs.append(turn_todo_spec(self))
        specs.extend(web_tool_specs(self))
        # WIRING:P4
        from nexo.subagent_orchestration import register_subagent_tools

        specs.extend(register_subagent_tools(self))
        # WIRING:P8
        from nexo.tools_intercom import register_intercom_tools

        specs.extend(register_intercom_tools(self))
        return {spec.name: spec for spec in specs}

    def contracts(self) -> tuple[dict[str, object], ...]:
        """Machine-readable contract for every registered tool."""
        return tuple(spec.contract() for spec in self._specs.values())

    # --- navegacion respaldada por el grafo (Ola E; solo lectura, sin aprobacion) ---

    def retrieve_context(self, query: str, max_chunks: int = 6) -> ToolResult:
        package = RetrievalEngine(self.inventory, embedding_store=self.embedding_store).assemble(
            query=query,
            mode="programacion",
            active_context="",
            max_chunks=max_chunks,
            max_chars=self.max_output_chars,
            max_tokens=1600,
        )
        return ToolResult(
            "retrieve_context",
            "ok",
            package.assembled_context,
            {"selected_paths": list(package.selected_paths), "approx_tokens": package.approx_tokens},
        )

    def run_tests(self, approved: bool = False, paths: list[str] | None = None) -> ToolResult:
        pending = (
            self.shell_runner.prepare_internal_test_action(paths=paths)
            if paths is not None
            else self.shell_runner.prepare_internal_test_action()
        )
        if pending is None:
            return ToolResult(
                "run_tests", "ok", "No existe carpeta tests/; validacion semantica omitida.", {"skipped": True}
            )
        if self.filesystem_scope_resolver.conversation_scope is not None:
            result = self.run_command_service.run_command(
                pending.argv,
                cwd=pending.cwd,
                approved=bool(approved),
                timeout_seconds=float(self.shell_runner.timeout_seconds),
            )
            return ToolResult(
                "run_tests",
                "ok" if result.ok else ("blocked" if result.requires_approval else "failed"),
                result.output or result.preview,
                {
                    "command_id": result.command_id,
                    "command": result.command,
                    "cwd": result.cwd,
                    "returncode": result.returncode,
                    "preview": result.preview,
                    "status": result.status,
                    **result.artifacts,
                },
                requires_approval=result.requires_approval,
                blocked_reason="tests_require_approval" if result.requires_approval else result.status,
            )
        if pending.requires_confirmation:
            return ToolResult(
                "run_tests",
                "blocked",
                "La politica actual exige aprobacion para ejecutar tests.",
                {"risk_class": pending.risk_class},
                requires_approval=True,
                blocked_reason="tests_require_approval",
            )
        result = self.shell_runner.execute(pending)
        rendered = result.render(self.max_output_chars)
        return ToolResult(
            "run_tests",
            "ok" if result.returncode == 0 else "failed",
            rendered,
            {"command": result.command_text, "returncode": result.returncode},
            blocked_reason="" if result.returncode == 0 else "tests_failed",
        )

    def run_command(
        self,
        command: str | list[str] | tuple[str, ...],
        cwd: str | None = None,
        approved: bool = False,
        timeout_seconds: float = 120.0,
    ) -> ToolResult:
        result = self.run_command_service.run_command(
            command,
            cwd=cwd,
            approved=bool(approved),
            timeout_seconds=timeout_seconds,
        )
        return ToolResult(
            "run_command",
            "ok" if result.ok else ("blocked" if result.requires_approval else "failed"),
            result.output or result.preview,
            {
                "command_id": result.command_id,
                "command": result.command,
                "cwd": result.cwd,
                "returncode": result.returncode,
                "preview": result.preview,
                "status": result.status,
                **result.artifacts,
            },
            requires_approval=result.requires_approval,
            blocked_reason="command_requires_approval" if result.requires_approval else result.status,
        )

    def run_read_only_command(self, command: str, approved: bool = False) -> ToolResult:
        if self.filesystem_scope_resolver.conversation_scope is not None:
            result = self.run_command_service.run_command(
                command,
                approved=bool(approved),
                timeout_seconds=float(self.shell_runner.timeout_seconds),
            )
            return ToolResult(
                "run_read_only_command",
                "ok" if result.ok else ("blocked" if result.requires_approval else "failed"),
                result.output or result.preview,
                {
                    "command_id": result.command_id,
                    "command": result.command,
                    "cwd": result.cwd,
                    "returncode": result.returncode,
                    "preview": result.preview,
                    "status": result.status,
                    **result.artifacts,
                },
                requires_approval=result.requires_approval,
                blocked_reason="command_requires_approval" if result.requires_approval else result.status,
            )
        pending = self.shell_runner.prepare_command(command)
        if pending.requires_confirmation:
            return ToolResult(
                "run_read_only_command",
                "blocked",
                "El comando no es read-only o requiere aprobacion.",
                {"risk_class": pending.risk_class, "confirmation_policy": pending.confirmation_policy},
                requires_approval=True,
                blocked_reason="command_requires_approval",
            )
        result = self.shell_runner.execute(as_agent_origin(pending))
        return ToolResult(
            "run_read_only_command",
            "ok" if result.returncode == 0 else "failed",
            result.render(self.max_output_chars),
            {"command": result.command_text, "returncode": result.returncode},
        )


ACTION_REGISTRY: dict[ActionKind, Callable[..., ToolResult]] = {
    ActionKind.INSPECT_PROJECT: AgentToolRegistry.inspect_project,
    ActionKind.REFRESH_INVENTORY: AgentToolRegistry.refresh_inventory,
    ActionKind.RETRIEVE_CONTEXT: AgentToolRegistry.retrieve_context,
    ActionKind.SEARCH_REPO: AgentToolRegistry.search_repo,
    ActionKind.LIST_ROOTS: AgentToolRegistry.list_roots,
    ActionKind.SEARCH_FILES: AgentToolRegistry.search_files,
    ActionKind.READ_FILE: AgentToolRegistry.read_file,
    ActionKind.READ_MANY_FILES: AgentToolRegistry.read_many_files,
    ActionKind.LIST_DIR: AgentToolRegistry.list_dir,
    ActionKind.EXPAND_DEPENDENCIES: AgentToolRegistry.expand_dependencies,
    ActionKind.READ_RELATED_TESTS: AgentToolRegistry.read_related_tests,
    ActionKind.RUN_TESTS: AgentToolRegistry.run_tests,
    ActionKind.RUN_READ_ONLY_COMMAND: AgentToolRegistry.run_read_only_command,
    ActionKind.RUN_COMMAND: AgentToolRegistry.run_command,
    ActionKind.WRITE_FILE: AgentToolRegistry.write_file,
    ActionKind.APPLY_FILE_DIFF: AgentToolRegistry.apply_file_diff,
    ActionKind.MULTI_EDIT_FILE: AgentToolRegistry.multi_edit_file,
    ActionKind.MOVE_PATH: AgentToolRegistry.move_path,
    ActionKind.RENAME_PATH: AgentToolRegistry.rename_path,
    ActionKind.DELETE_PATH: AgentToolRegistry.delete_path,
    ActionKind.ADD_WORKING_DIRECTORY: AgentToolRegistry.add_working_directory,
    ActionKind.OPEN_AS_PROJECT: AgentToolRegistry.open_as_project,
    ActionKind.PROPOSE_PATCH: AgentToolRegistry.propose_patch,
    ActionKind.PREVIEW_PATCH: AgentToolRegistry.preview_patch,
    ActionKind.CLASSIFY_PATCH_RISK: AgentToolRegistry.classify_patch_risk,
    ActionKind.APPLY_PATCH: AgentToolRegistry.apply_patch,
    ActionKind.VERIFY_PATCH: AgentToolRegistry.verify_patch,
    ActionKind.ROLLBACK_PATCH: AgentToolRegistry.rollback_patch,
    ActionKind.REPAIR_PATCH: AgentToolRegistry.repair_patch,
    ActionKind.FINAL_REPORT: AgentToolRegistry.final_report,
}
