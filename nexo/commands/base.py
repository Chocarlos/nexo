from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import PendingAction, SafeShellRunner

if TYPE_CHECKING:
    from nexo.contracts import PendingPlan, ReasoningEffort, TaskRuntimeState
    from nexo.patcher import PendingPatch, RepoPatcher


OLLAMA_STATUS_TIMEOUT_SECONDS = 1.0
JsonDict = dict[str, Any]


@dataclass(frozen=True)
class CommandContext:
    project_context: ProjectContextManager
    inventory: ProjectInventory
    activity_logger: ActivityLogger
    shell_runner: SafeShellRunner
    patcher: RepoPatcher
    current_mode: str
    last_task_state: TaskRuntimeState | None
    pending_action: PendingAction | None
    pending_patch: PendingPatch | None
    max_file_read_chars: int
    max_command_output_chars: int
    pending_plan: PendingPlan | None = None
    embedding_status: str = ""
    model_status: str = ""
    model_registry: Any = None
    model_caller: Any = None
    model_config_manager: Any = None
    provider_registry: Any = None
    model_runtime: JsonDict | None = None
    dream_status: Any = ""
    patch_retry_count: int = 0
    pipeline: Any = None
    context_drift: Any = None
    workflow_store: Any = None
    learning_runtime: Any = None
    session_turn_count: int = 0
    show_reasoning: bool = False
    reasoning_effort_override: str = ""
    safety_monitor: Any = None
    agent_runtime: Any = None
    event_bus: Any = None
    operational_memory: Any = None
    user_config_manager: Any = None
    tool_registry: Any = None
    tool_evidence_ledger: Any = None
    # Resto del comando /repair retirado: sin consumidor en nexo/commands/;
    # se conserva el campo para no romper constructores de pruebas heredados.
    repair_callback: Callable[[str, ReasoningEffort], Any] | None = None
    live_benchmark_callback: Callable[[str], str] | None = None
    model_reload_callback: Callable[[object], None] | None = None
    command_plugin_diagnostics: tuple[str, ...] = ()
    conversation_scope: Any = None
    conversation_scope_store: Any = None
    # Ola D (/compact): lectura del historial que ve el modelo y tope del resumen rodante.
    memory_snapshot: Callable[[], tuple[list[dict[str, object]], str]] | None = None
    summary_max_chars: int = 2500


@dataclass(frozen=True)
class CommandResult:
    handled: bool
    user_message: str | None = None
    memory_note: str | None = None
    context_note: str | None = None
    new_mode: str | None = None
    open_project_path: str | None = None
    clear_memory: bool = False
    pending_action: PendingAction | None = None
    clear_pending_action: bool = False
    pending_patch: PendingPatch | None = None
    pending_plan: PendingPlan | None = None
    task_state: TaskRuntimeState | None = None
    clear_pending_patch: bool = False
    clear_pending_plan: bool = False
    refresh_inventory: bool = False
    invalidate_paths: tuple[str, ...] = ()
    inject_followup: str | None = None
    cloud_grant_attempt_id: str = ""
    followup_progress_message: str | None = None
    preserve_patch_retry_count: bool = False
    patch_retry_count: int = 0
    show_reasoning: bool | None = None
    reasoning_effort_override: str | None = None
    permission_mode: str | None = None
    automatic_warning_accepted: bool = False
    # /web: nivel de red de la conversacion (off|docs|todo); lo aplica el engine al ConversationScope.
    network_access: str | None = None
    add_working_directory_path: str | None = None
    # Ola D (/compact): reemplaza el resumen rodante y vacia el historial del modelo (el transcript
    # visible NO se toca). `compact_keep_recent` conserva los ultimos N mensajes literales (cola
    # viva #0229: el turno siguiente no pierde la ultima pregunta/respuesta exacta).
    compact_summary: str | None = None
    compact_keep_recent: int = 0


class CommandPlugin:
    """Base class for commands.

    External plugins loaded through NEXO_COMMAND_PLUGINS (legacy CHATBOT_COMMAND_PLUGINS) must expose a
    MANIFEST attribute that can be validated as PluginManifest.
    """

    def handle(self, user_input: str, context: CommandContext) -> CommandResult:
        raise NotImplementedError
