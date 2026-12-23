from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from nexo.commands import CommandContext, CommandResult
from nexo.event_bus import AgentEvent
from nexo.validator import ValidationResult

LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from nexo.agent_runtime import AgentRuntime
    from nexo.commands import LocalCommandHandler
    from nexo.config import Settings
    from nexo.context_drift import ContextDriftDetector
    from nexo.contracts import PendingPlan, TaskRuntimeState
    from nexo.conversation_scope import ConversationScope, ConversationScopeStore
    from nexo.core import ChatbotEngine
    from nexo.embeddings import LocalEmbeddingStore
    from nexo.event_bus import EventBus
    from nexo.inventory import ProjectInventory
    from nexo.learning import LearningEngine
    from nexo.learning_runtime import LearningRuntime
    from nexo.model_config_manager import ModelConfigManager
    from nexo.operational_memory import OperationalMemory
    from nexo.patcher import PendingPatch, RepoPatcher
    from nexo.pipeline import AgentPipeline
    from nexo.replay import TaskReplayEngine
    from nexo.safety_monitor import SafetyMonitor
    from nexo.session import SessionManager
    from nexo.shell_runner import PendingAction, SafeShellRunner
    from nexo.storage import JsonlStore
    from nexo.tool_evidence import ToolEvidenceLedger
    from nexo.tools import AgentToolRegistry


LOCAL_FILE_RE = re.compile(
    r"(?P<path>[A-Za-z0-9_./\\-]+\.(?:py|js|jsx|ts|tsx|json|md|toml|ya?ml|txt|ini|cfg|html|css|sql|go|java|rs))",
    re.IGNORECASE,
)
QUOTED_PATH_RE = re.compile(r"[\"'](?P<path>[^\"']+)[\"']")
DIR_REQUEST_RE = re.compile(
    r"\b(?:lista|listar|listame|l[íi]stame)\b(?:\s+(?:la|el))?(?:\s+(?:carpeta|directorio|folder|dir))?\s+(?P<path>[A-Za-z0-9_./\\-]+)",
    re.IGNORECASE,
)
WINDOWS_ABSOLUTE_RE = re.compile(r"(?P<path>[A-Za-z]:\\[^\n\"']+)")
# Unquoted paths copied from a Linux terminal can include spaces (for example,
# the workspace itself). Capture the full absolute segment and strip a polite
# request suffix below instead of silently resolving only its last component.
POSIX_ABSOLUTE_RE = re.compile(r"(?P<path>/(?:[^\n\"']+))")
PATH_REQUEST_SUFFIX_RE = re.compile(
    r"\s+(?:por\s+favor|porfa|gracias|please)(?:[?.!,;:]|\s)*$",
    re.IGNORECASE,
)
READ_PATH_MARKERS = (
    "lee",
    "leer",
    "abre",
    "abrir",
    "muestra",
    "mostrar",
    "ensena",
    "enseña",
    "busca",
    "buscar",
    "buscame",
    "búscame",
    "encuentra",
    "localiza",
)
LIST_PATH_MARKERS = ("lista", "listar", "listame", "lístame")
PROJECT_MARKERS = (
    ".git",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "requirements.txt",
)


@dataclass(frozen=True)
class LocalInputTarget:
    path: Path
    action: str


class CoreRuntimeSupportMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Atributos aportados por la clase host efectiva (ChatbotEngine, via TurnCoordinator).
        settings: Settings
        inventory: ProjectInventory
        pipeline: AgentPipeline
        patcher: RepoPatcher
        shell_runner: SafeShellRunner
        replay_engine: TaskReplayEngine
        session: SessionManager
        agent_runtime: AgentRuntime
        command_handler: LocalCommandHandler
        context_drift: ContextDriftDetector
        embedding_store: LocalEmbeddingStore
        event_bus: EventBus
        learning_engine: LearningEngine
        learning_runtime: LearningRuntime
        operational_memory: OperationalMemory
        safety_monitor: SafetyMonitor
        model_config_manager: ModelConfigManager | None
        tool_evidence_ledger: ToolEvidenceLedger | None
        tool_registry: AgentToolRegistry
        workflow_store: JsonlStore
        last_task_state: TaskRuntimeState | None
        pending_action: PendingAction | None
        pending_patch: PendingPatch | None
        pending_plan: PendingPlan | None
        active_context: str
        mode: str
        last_model_alias_used: str
        reasoning_effort_override: str
        turn_count: int
        show_reasoning: bool

        # Metodo aportado por un mixin hermano (CoreTurnProcessingMixin).
        def process(self, user_input: str, progress_callback: object = None, stream_callback: object = None) -> str: ...

        # Classmethod aportado por la clase host (ChatbotEngine).
        @classmethod
        def _create_for_project(
            cls, settings: Settings, project_path: Path, *, resume_jobs: bool = True
        ) -> ChatbotEngine: ...
        @classmethod
        def _create_for_conversation_scope(
            cls,
            settings: Settings,
            scope: ConversationScope,
            store: ConversationScopeStore,
            *,
            resume_jobs: bool = True,
        ) -> ChatbotEngine: ...

    def clear_memory(self) -> None:
        self.session.clear()

    def _apply_command_result(self, result: CommandResult, user_input: str) -> None:
        self._apply_conversation_scope_result(result)
        self._store_replay_if_rollback(result)
        if result.invalidate_paths:
            self.context_drift.invalidate(result.invalidate_paths)
            invalidated = self.pipeline.invalidate_cache(result.invalidate_paths)
            if invalidated:
                self.activity_logger.info("Cache de lecturas invalidado: " + ", ".join(invalidated))
        self.session.apply_command_result(
            result,
            user_input,
            activity_logger=self.activity_logger,
            inventory=self.inventory,
            learning_engine=self.learning_engine,
            learning_runtime=self.learning_runtime,
            refresh_learning_profile=self._refresh_learning_profile,
        )

    def close(self) -> None:
        """Cierra conexiones MCP y revoca decisiones pendientes, idempotente."""
        from nexo.mcp_runtime import McpRuntimeRegistry

        client = getattr(self.tool_registry, "mcp_runtime", None)
        if isinstance(client, McpRuntimeRegistry):
            client.close()

    def _build_command_context(self, patch_retry_count: int) -> CommandContext:
        return CommandContext(
            project_context=self.project_context,
            inventory=self.inventory,
            activity_logger=self.activity_logger,
            shell_runner=self.shell_runner,
            patcher=self.patcher,
            current_mode=self.mode,
            last_task_state=self.last_task_state,
            pending_action=self.pending_action,
            pending_patch=self.pending_patch,
            pending_plan=self.pending_plan,
            max_file_read_chars=self.settings.max_file_read_chars,
            max_command_output_chars=self.settings.max_command_output_chars,
            embedding_status=self._embedding_status_line(),
            model_status=self._model_status_line(),
            model_registry=self.model_registry,
            model_caller=self.model_caller,
            model_config_manager=self.model_config_manager,
            provider_registry=self.provider_registry,
            model_runtime=self.model_caller.runtime_snapshot(
                requested_alias=self.last_model_alias_used or "local_default"
            ),
            dream_status=self._dream_status_snapshot(),
            patch_retry_count=patch_retry_count,
            pipeline=self.pipeline,
            context_drift=self.context_drift,
            workflow_store=self.workflow_store,
            learning_runtime=self.learning_runtime,
            session_turn_count=self.turn_count,
            memory_snapshot=self.session.memory.snapshot,
            summary_max_chars=self.settings.summary_max_chars,
            show_reasoning=self.show_reasoning,
            reasoning_effort_override=self.reasoning_effort_override,
            safety_monitor=self.safety_monitor,
            agent_runtime=self.agent_runtime,
            event_bus=self.event_bus,
            operational_memory=self.operational_memory,
            user_config_manager=getattr(self, "user_config_manager", None),
            tool_registry=self.tool_registry,
            tool_evidence_ledger=self.tool_evidence_ledger,
            live_benchmark_callback=self.process,
            model_reload_callback=self._reload_model_registry,
            command_plugin_diagnostics=self.command_handler.load_errors,
            conversation_scope=getattr(self, "conversation_scope", None),
            conversation_scope_store=getattr(self, "conversation_scope_store", None),
        )

    def _restore_pending_approval_after_restart(self) -> None:
        from nexo.patcher import PendingPatch
        from nexo.runtime.native_tool_approval import is_native_job

        if self.session.pending_action is not None:
            return
        pending_jobs = self.agent_runtime.pending_approvals()
        if not pending_jobs:
            return
        ordered_jobs = sorted(pending_jobs, key=lambda item: (item.updated_at, item.job_id))
        if self.session.pending_patch is not None:
            for candidate in ordered_jobs:
                patch = PendingPatch.from_dict(candidate.pending_patch)
                if patch is not None and patch.changes == self.session.pending_patch.changes:
                    self.agent_runtime.active_job_id = candidate.job_id
                    break
            return
        job = ordered_jobs[0]
        self.agent_runtime.active_job_id = job.job_id
        if is_native_job(job):
            return  # El bridge reconstruye job_id/token desde el pendiente durable, no desde shell.
        pending_action = self._pending_action_from_job_approval(job)
        self.session.pending_action = pending_action
        self.activity_logger.info(f"Aprobacion pendiente restaurada tras reinicio: {job.job_id}")

    def _pending_action_from_job_approval(self, job):
        from nexo.shell_runner import PendingAction

        artifact = job.artifacts.get("pending_action") if isinstance(job.artifacts, dict) else None
        risk_class = ""
        confirmation_policy = "confirm"
        if isinstance(artifact, dict):
            risk_class = str(artifact.get("risk_class", "") or "")
            confirmation_policy = str(artifact.get("confirmation_policy", "") or "confirm")
        return PendingAction(
            description=f"Aprobacion pendiente para job {job.job_id}: {job.objective[:120]}",
            argv=[],
            cwd=str(self.project_context.profile.root_path),
            requires_confirmation=True,
            origin=f"agent_runtime:{job.job_id}",
            risk_class=risk_class or "JOB_APPROVAL",
            confirmation_policy=confirmation_policy,
            log_output=False,
        )

    def _handle_context_drift(self) -> None:
        stale_paths = self.context_drift.check_drift()
        if not stale_paths:
            return
        invalidated = self.pipeline.invalidate_cache(stale_paths)
        self.inventory.refresh(force=True, paths=stale_paths)
        self.learning_engine.invalidate()
        self.learning_runtime.mark_dirty()
        self.activity_logger.info(
            "Context drift detectado; cache invalidado para: " + ", ".join(invalidated or stale_paths)
        )
        self.event_bus.emit(
            AgentEvent(
                event_type="drift_detected",
                source="context_drift",
                payload={"paths": list(stale_paths)},
                severity="warning",
            )
        )

    def _store_replay_if_rollback(self, result: CommandResult) -> None:
        rolled_back_state = result.task_state and result.task_state.status == "rolled_back"
        rollback_text = "revertido automaticamente" in (result.user_message or "").lower()
        if not rolled_back_state and not rollback_text:
            return
        issues = tuple(
            line.strip("- ")
            for line in (result.user_message or "").splitlines()
            if line.strip() and "patch" not in line.lower()
        )
        self.replay_engine.store(
            self.last_pipeline_run,
            ValidationResult(status="REVISE", issues=issues or ("Rollback automatico post-patch.",)),
        )

    def _open_project(self, project_path: Path) -> str:
        from nexo.tools import PROJECT_OPEN_REFUSED_PREFIX

        if not project_path.exists() or not project_path.is_dir():
            return f"{PROJECT_OPEN_REFUSED_PREFIX}: {project_path}"
        from nexo.active_repos import default_active_repo_registry

        blocked = default_active_repo_registry().check_project_open(project_path)
        if blocked:
            return f"{PROJECT_OPEN_REFUSED_PREFIX}: {blocked}"
        self.activity_logger.info(f"Cambio de proyecto solicitado: {project_path}")
        scope = getattr(self, "conversation_scope", None)
        store = getattr(self, "conversation_scope_store", None)
        if scope is not None and store is not None:
            previous_scope = scope
            scope = store.update(
                scope.conversation_id,
                lambda current: current.open_as_project(project_path, data_root=store.data_root),
            )
            try:
                replacement = self._create_for_conversation_scope(self.settings, scope, store)
            except Exception:
                # Sin engine nuevo no hay proyecto nuevo: el scope persistido vuelve al anterior.
                try:
                    store.update(previous_scope.conversation_id, lambda _current: previous_scope)
                except Exception as rollback_exc:
                    # El error original manda; el fallo del rollback solo deja rastro (tipo, sin texto).
                    LOGGER.warning("No se pudo restaurar el scope de conversacion (%s)", type(rollback_exc).__name__)
                raise
            self._adopt_project_engine(replacement)
        else:
            self._adopt_project_engine(self._create_for_project(self.settings, project_path))
        report = self.inventory.build_inventory_report()
        return f"Proyecto abierto: {self.project_context.profile.root_path}\n\n{report}"

    def _add_working_directory(self, directory: Path) -> str:
        scope = getattr(self, "conversation_scope", None)
        store = getattr(self, "conversation_scope_store", None)
        if scope is None or store is None:
            return "Esta sesion no admite carpetas de conversacion."
        updated = store.update(
            scope.conversation_id,
            lambda current: (
                current.with_primary_working_directory(directory)
                if current.primary_working_directory is None
                else current.with_additional_working_directory(directory)
            ),
        )
        # Una carpeta de trabajo no activa RAG ni cambia el proyecto tecnico. El
        # resolver es compartido por runtime, tools y model caller, por lo que
        # actualizarlo in-place evita construir un segundo engine y duplicar sus
        # recursos de runtime.
        self.conversation_scope = updated
        resolver = getattr(self.tool_registry, "filesystem_scope_resolver", None)
        if resolver is not None:
            resolver.conversation_scope = updated
        return f"Carpeta de trabajo anadida: {directory.resolve()}"

    def _adopt_project_engine(self, replacement) -> None:
        # Swap completo de estado al cambiar de proyecto: copiar los
        # sub-contenedores (y los campos planos/computados) es equivalente al
        # antiguo copiado campo a campo, pero mantiene un unico punto de verdad.
        if self.tool_registry is not replacement.tool_registry:
            self.close()
        self.settings = replacement.settings
        self.project_context = replacement.project_context
        self.activity_logger = replacement.activity_logger
        self.models = replacement.models
        self.analysis = replacement.analysis
        self.memory_services = replacement.memory_services
        self.runtime_services = replacement.runtime_services
        self.conversation_scope = replacement.conversation_scope
        self.conversation_scope_store = replacement.conversation_scope_store
        self.model_caller = replacement.model_caller
        self.last_pipeline_run = None
        self.session.last_model_alias_used = ""
        self.session.model_notice = ""
        self.response_cycle = replacement.response_cycle
        self.exchange_recorder = replacement.exchange_recorder
        self.intent_classifier = replacement.intent_classifier
        self.tool_registry = replacement.tool_registry
        self.mission_controller = replacement.mission_controller
        self.operational_claim_guard = replacement.operational_claim_guard

    def _apply_conversation_scope_result(self, result: CommandResult) -> None:
        if not result.permission_mode and not result.network_access:
            return
        scope = getattr(self, "conversation_scope", None)
        store = getattr(self, "conversation_scope_store", None)
        if scope is None or store is None:
            return

        def change(current):
            if result.permission_mode:
                current = current.with_permission_mode(
                    result.permission_mode,
                    warning_accepted=result.automatic_warning_accepted,
                )
            if result.network_access:
                current = current.with_network_access(result.network_access)
            return current

        updated = store.update(scope.conversation_id, change)
        self.conversation_scope = updated
        resolver = getattr(self.tool_registry, "filesystem_scope_resolver", None)
        if resolver is not None:
            resolver.conversation_scope = updated

    def _refresh_learning_profile(self, *, force: bool = False):
        snapshot = self.learning_runtime.refresh_profile(force=force)
        self.learning_profile = snapshot.profile
        self.learning_context = snapshot.context
        return self.learning_profile

    def _load_learning_context(self) -> str:
        self.learning_context = self.learning_runtime.load_learning_context()
        self.learning_profile = self.learning_runtime.current().profile
        return self.learning_context

    def _project_convention_lines(self) -> list[str]:
        return self.learning_engine.project_convention_lines()

    def _frequent_error_lines(self, rows: list[dict[str, object]]) -> list[str]:
        return self.learning_engine._frequent_error_lines(rows)

    def _maybe_reflect(self, route, retrieval, response: str) -> None:
        self.last_reflection_turn = self.learning_runtime.maybe_reflect(
            route=route,
            retrieval=retrieval,
            response=response,
            turn_count=self.turn_count,
            last_reflection_turn=self.last_reflection_turn,
            reflection_interval_turns=self.settings.reflection_interval_turns,
        )

    def _maybe_run_dream_cycle(self) -> bool:
        result = self.learning_runtime.maybe_run_dream_cycle(
            turn_count=self.turn_count,
            last_dream_turn=self.last_dream_turn,
            last_dream_at=self.last_dream_at,
            dream_interval_turns=self.settings.dream_interval_turns,
            dream_interval_seconds=self.settings.dream_interval_seconds,
        )
        self.last_dream_turn = result.last_dream_turn
        self.last_dream_at = result.last_dream_at
        self.learning_profile = result.snapshot.profile
        self.learning_context = result.snapshot.context
        return result.ran

    def background_tick(self) -> object:
        runtime_result = self.agent_runtime.tick()
        dream_status = self.learning_runtime.dream_scheduler.evaluate(
            turn_count=self.turn_count,
            last_dream_turn=self.last_dream_turn,
            last_dream_at=self.last_dream_at,
        )
        dream_ran = False
        if dream_status.due:
            result = self.learning_runtime.maybe_run_dream_cycle(
                turn_count=self.turn_count,
                last_dream_turn=self.last_dream_turn,
                last_dream_at=self.last_dream_at,
                dream_interval_turns=self.settings.dream_interval_turns,
                dream_interval_seconds=self.settings.dream_interval_seconds,
                force=True,
            )
            self.last_dream_turn = result.last_dream_turn
            self.last_dream_at = result.last_dream_at
            self.learning_profile = result.snapshot.profile
            self.learning_context = result.snapshot.context
            dream_ran = result.ran
        return {
            "job_id": getattr(runtime_result, "job_id", "") if runtime_result else "",
            "job_status": getattr(runtime_result, "status", "") if runtime_result else "",
            "dream_ran": dream_ran,
            "dream_status": dream_status.to_dict(),
        }

    def _dream_context(self) -> str:
        return self.learning_runtime.dream_context()

    def _embedding_status_line(self) -> str:
        status = self.embedding_store.status()
        detail = status.detail or "sin detalle"
        if status.backend == "sentence-transformers":
            return f"{status.backend}/{status.model_name} ({detail})"
        if status.backend == "hash":
            return f"hash (fallback local) - backend semantico no disponible ({detail})"
        if status.backend == "disabled":
            return "desactivados"
        return f"{status.backend} ({detail})"

    def _model_status_line(self) -> str:
        return self.model_caller.model_status_line()

    def _reload_model_registry(self, registry) -> None:
        self.model_registry = registry
        self.model_caller.reload_registry(registry)
        self.provider_registry = self.model_caller.providers
        self.model_selection_policy = self.model_caller.selection_policy

    def _dream_status_snapshot(self) -> dict[str, object]:
        status = self.learning_runtime.dream_scheduler.evaluate(
            turn_count=self.turn_count,
            last_dream_turn=self.last_dream_turn,
            last_dream_at=self.last_dream_at,
        )
        snapshot = status.to_dict()
        snapshot["dream_file"] = str(self.project_context.profile.dream_file)
        snapshot["meta_reflection_file"] = str(self.project_context.profile.meta_reflection_file)
        return snapshot

    @staticmethod
    def _normalize_agent_query(user_input: str) -> str:
        stripped = user_input.strip()
        if stripped.lower().startswith("/generate "):
            return stripped[10:].strip()
        return user_input

    def _handle_local_path_input(self, user_input: str) -> str | None:
        target = self._resolve_local_input_target(user_input)
        if target is None:
            return None
        candidate = target.path
        self.activity_logger.info(f"Ruta local detectada automaticamente: {user_input} -> {candidate}")
        if target.action == "offer_directory":
            return self._directory_choice_message(candidate)

        tool_name = "list_dir" if target.action == "list_dir" else "read_file"
        kwargs: dict[str, object] = {
            "path": str(candidate),
            "_source": "command_context",
            "_job_id": getattr(self.agent_runtime, "active_job_id", ""),
        }
        if tool_name == "read_file":
            kwargs["max_chars"] = self.settings.max_file_read_chars
        result = self.tool_registry.execute(
            tool_name,
            **kwargs,
        )
        if not result.ok:
            verb = "listar" if tool_name == "list_dir" else "abrir"
            return f"No pude {verb} la ruta: {result.blocked_reason or result.output}"
        path = result.artifacts.get("path", str(candidate))
        title = "Directorio listado" if tool_name == "list_dir" else "Archivo abierto"
        rendered = f"{title}: {path}\n\n{result.output}"
        if tool_name == "read_file":
            suggested_project = self._suggest_external_project(candidate)
            if suggested_project is not None:
                rendered = (
                    f"{rendered}\n\n"
                    "Este archivo parece pertenecer a otro proyecto. No cambie el proyecto activo. "
                    f"Si quieres abrirlo explicitamente, usa `/open-as-project {suggested_project}`."
                )
        self._apply_command_result(
            CommandResult(
                handled=True,
                user_message=rendered,
                memory_note=f"Se resolvio la ruta local {Path(str(path)).name} con {tool_name}.",
                context_note=rendered,
            ),
            user_input,
        )
        return rendered

    def _resolve_local_input_target(self, user_input: str) -> LocalInputTarget | None:
        stripped = user_input.strip()
        if not stripped or stripped.startswith("/"):
            return None
        if stripped.lower() in {"si, ejecutar", "sÃ­, ejecutar", "salir", "exit", "quit"}:
            return None
        if "\n" in stripped:
            return None

        raw_path = stripped.strip('"').strip("'")
        candidate = self._resolve_existing_path(raw_path)
        if candidate is not None:
            return LocalInputTarget(candidate, "offer_directory" if candidate.is_dir() else "read_file")

        operation = self._local_path_operation(stripped)
        if not operation:
            return None
        embedded = self._extract_embedded_local_path(stripped, operation=operation)
        if not embedded:
            return None
        candidate = self._resolve_existing_path(embedded)
        if candidate is None:
            return None
        if candidate.is_dir():
            return LocalInputTarget(candidate, "list_dir" if operation == "list_dir" else "offer_directory")
        return LocalInputTarget(candidate, "read_file")

    def _resolve_existing_path(self, raw_path: str) -> Path | None:
        cleaned = raw_path.strip().strip('"').strip("'").strip(".,:;")
        if not cleaned:
            return None
        candidates: list[Path] = []
        parsed = Path(cleaned)
        if parsed.is_absolute():
            candidates.append(parsed.resolve())
        else:
            candidates.append((self.project_context.profile.root_path / cleaned).resolve())
            candidates.append((Path.cwd() / cleaned).resolve())
        for candidate in candidates:
            if candidate.exists() and (candidate.is_file() or candidate.is_dir()):
                return candidate
        if any(separator in cleaned for separator in ("/", "\\")):
            return None
        lowered = cleaned.lower()
        matches = [
            (self.project_context.profile.root_path / entry.path).resolve()
            for entry in self.inventory.snapshot.files
            if Path(entry.path).name.lower() == lowered or entry.path.lower() == lowered
        ]
        existing = [path for path in matches if path.exists() and (path.is_file() or path.is_dir())]
        if len(existing) == 1:
            return existing[0]
        return None

    @staticmethod
    def _local_path_operation(text: str) -> str:
        lowered = text.lower()
        words = set(re.findall(r"[a-záéíóúñü]+", lowered, flags=re.IGNORECASE))
        if any(marker in words for marker in LIST_PATH_MARKERS):
            return "list_dir"
        if any(marker in words for marker in READ_PATH_MARKERS):
            return "read_file"
        return ""

    @staticmethod
    def _extract_embedded_local_path(text: str, *, operation: str) -> str:
        quoted = QUOTED_PATH_RE.search(text)
        if quoted:
            return quoted.group("path")
        windows_path = WINDOWS_ABSOLUTE_RE.search(text)
        if windows_path:
            return PATH_REQUEST_SUFFIX_RE.sub("", windows_path.group("path")).strip().strip(".,:;")
        posix_path = POSIX_ABSOLUTE_RE.search(text)
        if posix_path:
            return PATH_REQUEST_SUFFIX_RE.sub("", posix_path.group("path")).strip().strip(".,:;")
        if operation == "list_dir":
            directory = DIR_REQUEST_RE.search(text)
            if directory:
                return directory.group("path")
        file_path = LOCAL_FILE_RE.search(text)
        if file_path:
            return file_path.group("path")
        return ""

    def _directory_choice_message(self, candidate: Path) -> str:
        project_hint = ""
        if self._looks_like_project_root(candidate):
            project_hint = " La carpeta parece contener un proyecto."
        return (
            f"Carpeta detectada: {candidate}.{project_hint}\n\n"
            "No cambie el proyecto activo. Puedes usar "
            f"`/add-working-directory {candidate}` para trabajar con ella sin convertirla en proyecto, "
            f"`/open-as-project {candidate}` para activar RAG e instrucciones de proyecto, "
            f"o `lista la carpeta {candidate}` para inspeccionarla."
        )

    def _suggest_external_project(self, candidate: Path) -> Path | None:
        try:
            candidate.relative_to(self.project_context.profile.root_path)
            return None
        except ValueError:
            pass
        current = candidate if candidate.is_dir() else candidate.parent
        for possible_root in (current, *current.parents):
            if self._looks_like_project_root(possible_root):
                return possible_root
        return None

    @staticmethod
    def _looks_like_project_root(candidate: Path) -> bool:
        return candidate.is_dir() and any((candidate / marker).exists() for marker in PROJECT_MARKERS)

    @staticmethod
    def _looks_like_error_trace(text: str) -> bool:
        lowered = text.lower()
        return any(
            marker in lowered
            for marker in [
                "traceback",
                "exception",
                "error:",
                "module not found",
                "syntaxerror",
                "typeerror",
                "referenceerror",
                "stack trace",
                "failed",
                "cannot find",
                "undefined",
            ]
        )

    @staticmethod
    def _looks_like_fix_request(text: str) -> bool:
        lowered = text.lower()
        return any(
            marker in lowered
            for marker in [
                "arregla",
                "corrige",
                "soluciona",
                "repara",
                "fix",
            ]
        )

    @staticmethod
    def _looks_like_generate_request(text: str) -> bool:
        lowered = text.lower()
        return lowered.startswith("/generate ") or any(
            marker in lowered
            for marker in [
                "crea un modulo",
                "crear modulo",
                "genera un modulo",
                "nuevo modulo",
            ]
        )
