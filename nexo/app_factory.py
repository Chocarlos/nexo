from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from nexo.activity import ActivityLogger
from nexo.agent_actions import ActionExecutor
from nexo.agent_runtime import AgentRuntime
from nexo.code_graph import CodeKnowledgeGraph, build_code_graph
from nexo.commands import LocalCommandHandler
from nexo.config import Settings, load_graph_config
from nexo.context_drift import ContextDriftDetector
from nexo.conversation_scope import ConversationScope, ConversationScopeStore
from nexo.dream_scheduler import DreamScheduler
from nexo.embeddings import LocalEmbeddingStore
from nexo.engine_services import AnalysisServices, MemoryServices, ModelServices, RuntimeServices
from nexo.event_bus import EventBus
from nexo.execution_isolation import known_isolation
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine
from nexo.learning_runtime import LearningRuntime
from nexo.llm_providers.factory import ProviderRegistry
from nexo.lsp.manager import LspManager
from nexo.meta_reflector import MetaReflector
from nexo.model_config_manager import ModelConfigManager
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import ModelRegistry, with_effective_ollama_base_url
from nexo.modes import DEFAULT_MODE
from nexo.ollama_client import OllamaClient
from nexo.operational_memory import OperationalMemory
from nexo.patch_record import PatchRecordStore
from nexo.patch_snapshot_store import PatchSnapshotStore, patch_snapshots_enabled
from nexo.patcher import RepoPatcher
from nexo.pipeline import AgentPipeline
from nexo.project_context import ProjectContextManager
from nexo.prompting import PromptComposer
from nexo.provider_attachments import build_attachment_delivery_port
from nexo.replay import TaskReplayEngine
from nexo.review_agent import ReviewAgent
from nexo.safety_monitor import SafetyMonitor
from nexo.session import SessionManager
from nexo.shell_runner import SafeShellRunner
from nexo.strategy import StrategySelector
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.tools import AgentToolRegistry
from nexo.user_config import UserConfigManager
from nexo.validator import ResponseValidator


@dataclass(frozen=True)
class ModelRuntimeParts:
    manager: ModelConfigManager
    registry: ModelRegistry
    client: OllamaClient
    providers: ProviderRegistry
    selection_policy: ModelSelectionPolicy


@dataclass(frozen=True)
class DiagnosticRuntime:
    project_context: ProjectContextManager
    model_registry: ModelRegistry
    provider_registry: ProviderRegistry
    selection_snapshot: dict[str, object]
    tool_registry: AgentToolRegistry | None = None
    tool_evidence_ledger: ToolEvidenceLedger | None = None
    graph_snapshot: dict[str, object] | None = None


def _make_graph_dirty_tracker(code_graph: CodeKnowledgeGraph):
    """Handler de dirty-tracking basado en eventos: tras 'patch_applied', refresca SOLO
    los archivos tocados. No-op si el grafo no esta construido (update_files lo comprueba).

    El patcher tambien refresca directo como fallback para rutas que no emiten eventos;
    `update_files` es idempotente por content_hash, asi que si ambos caminos se activan
    el segundo normalmente cae en no-op."""

    def _handler(event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        applied = payload.get("applied_paths", [])
        if isinstance(applied, list) and applied:
            code_graph.update_files([str(path) for path in applied])  # batch (aristas cruzadas)

    return _handler


def _build_inventory(
    settings: Settings,
    project_context: ProjectContextManager,
    *,
    refresh: bool = True,
) -> ProjectInventory:
    inventory = ProjectInventory(
        project_context=project_context,
        index_file=project_context.profile.index_file,
        max_file_chars=settings.max_index_file_chars,
    )
    if project_context.profile.is_project and refresh:
        inventory.refresh()
    return inventory


def _build_model_runtime(
    settings: Settings,
    project_context: ProjectContextManager,
    scope_store: ConversationScopeStore | None = None,
) -> ModelRuntimeParts:
    manager = ModelConfigManager.from_settings(
        settings,
        project_root=project_context.profile.root_path,
        data_dir=project_context.profile.data_dir,
    )
    registry = manager.load_registry()
    # A15 (informe #25): un endpoint ollama remoto configurado (OLLAMA_BASE_URL)
    # es egress; se estampa en los perfiles para que el gate de cloud aplique.
    ollama_base_url = str(getattr(settings, "ollama_base_url", "http://localhost:11434") or "http://localhost:11434")
    registry = with_effective_ollama_base_url(registry, ollama_base_url)
    client = OllamaClient(
        base_url=ollama_base_url,
        model=settings.ollama_model,
        timeout_seconds=settings.request_timeout_seconds,
    )
    providers = ProviderRegistry.from_settings(
        settings,
        registry,
        ollama_client=client,
        attachment_port=build_attachment_delivery_port(scope_store),
    )
    selection_policy = ModelSelectionPolicy(
        settings=settings,
        model_registry=registry,
        providers=providers,
        benchmark_path=providers.benchmark_path(data_dir=project_context.profile.data_dir),
    )
    return ModelRuntimeParts(
        manager=manager,
        registry=registry,
        client=client,
        providers=providers,
        selection_policy=selection_policy,
    )


def _code_graph_snapshot(code_graph: CodeKnowledgeGraph | None) -> dict[str, object] | None:
    if code_graph is None:
        return None
    # Sin ensure_build_started(): `nexo doctor` es un proceso corto; lanzar el
    # build completo del grafo solo robaba CPU a los checks, retrasaba la salida
    # (hilo daemon parseando el repo al finalizar) y reportaba un "construyendose"
    # que nunca terminaba (ProjectMem #0016). Se informa el estado real.
    try:
        return code_graph.stats()
    except Exception:
        return None


def build_diagnostic_runtime(settings: Settings, project_path: Path | None = None) -> DiagnosticRuntime:
    """Construye el runtime liviano que usa `nexo doctor`.

    Vive junto al wiring del engine para evitar drift con `nexo.cli`: el CLI solo
    consume este contrato. Las piezas opcionales de tools/grafo degradan a None,
    de modo que DoctorRunner reporta WARN opcional en vez de romper onboarding.
    """
    project_context = ProjectContextManager.from_project_path(
        project_path or settings.workspace_path,
        settings.data_dir_name,
        max_scan_depth=settings.max_scan_depth,
    )
    model_parts = _build_model_runtime(settings, project_context)
    # La salud de backends (selection_snapshot) espera timeouts de red contra
    # servicios apagados; se solapa en un hilo con el indice/grafo local, que es
    # CPU e imports. result() propaga sus excepciones igual que antes.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="nexo-diag-selection") as pool:
        selection_future = pool.submit(model_parts.selection_policy.selection_snapshot)
        tool_registry, tool_evidence_ledger, graph_snapshot = _build_diagnostic_tools(settings, project_context)
        selection_snapshot = selection_future.result()
    return DiagnosticRuntime(
        project_context=project_context,
        model_registry=model_parts.registry,
        provider_registry=model_parts.providers,
        selection_snapshot=selection_snapshot,
        tool_registry=tool_registry,
        tool_evidence_ledger=tool_evidence_ledger,
        graph_snapshot=graph_snapshot,
    )


def _build_diagnostic_tools(
    settings: Settings, project_context: ProjectContextManager
) -> tuple[AgentToolRegistry | None, ToolEvidenceLedger | None, dict[str, object] | None]:
    tool_registry: AgentToolRegistry | None = None
    tool_evidence_ledger: ToolEvidenceLedger | None = None
    graph_snapshot: dict[str, object] | None = None
    try:
        # El diagnostico usa tools de lectura y el indice existente; refrescarlo
        # aqui recorreria y persistiria todo el repo antes de iniciar las sondas.
        inventory = _build_inventory(settings, project_context, refresh=False)
        code_graph = build_code_graph(load_graph_config(), inventory)
        patcher = RepoPatcher(
            project_context,
            risk_profile=settings.risk_profile,
            code_graph=code_graph,
        )
        tool_evidence_ledger = ToolEvidenceLedger.for_data_dir(project_context.profile.data_dir)
        tool_registry = AgentToolRegistry(
            project_context=project_context,
            inventory=inventory,
            patcher=patcher,
            shell_runner=SafeShellRunner(
                project_root=project_context.profile.root_path,
                timeout_seconds=settings.command_timeout_seconds,
                risk_profile=settings.risk_profile,
            ),
            tool_evidence_ledger=tool_evidence_ledger,
            max_read_chars=settings.max_file_read_chars,
            max_output_chars=settings.max_command_output_chars,
            risk_profile=settings.risk_profile or "safe_auto",
            code_graph=code_graph,
        )
        graph_snapshot = _code_graph_snapshot(code_graph)
    except Exception:
        return None, None, None
    return tool_registry, tool_evidence_ledger, graph_snapshot


def create_engine_for_project(
    engine_cls: type,
    settings: Settings,
    project_path: Path,
    *,
    resume_jobs: bool = True,
    refresh_inventory: bool = True,
):
    project_context = ProjectContextManager.from_project_path(
        project_path,
        settings.data_dir_name,
        max_scan_depth=settings.max_scan_depth,
    )
    return _create_engine_for_context(
        engine_cls,
        settings,
        project_context,
        resume_jobs=resume_jobs,
        refresh_inventory=refresh_inventory,
    )


def create_engine_for_conversation(
    engine_cls: type,
    settings: Settings,
    scope: ConversationScope,
    scope_store: ConversationScopeStore,
    *,
    resume_jobs: bool = True,
    refresh_inventory: bool = True,
):
    project_context = ProjectContextManager.from_conversation_scope(
        scope,
        scope_store.conversation_dir(scope.conversation_id) / "runtime",
        settings.data_dir_name,
        max_scan_depth=settings.max_scan_depth,
    )
    engine = _create_engine_for_context(
        engine_cls,
        settings,
        project_context,
        resume_jobs=resume_jobs,
        refresh_inventory=refresh_inventory,
        conversation_scope=scope,
        conversation_scope_store=scope_store,
    )
    return engine


def _create_engine_for_context(
    engine_cls: type,
    settings: Settings,
    project_context: ProjectContextManager,
    *,
    resume_jobs: bool,
    refresh_inventory: bool = True,
    conversation_scope: ConversationScope | None = None,
    conversation_scope_store: ConversationScopeStore | None = None,
):
    session_artifacts = SessionManager.create_for_project(
        project_context,
        default_mode=DEFAULT_MODE,
        max_messages=settings.max_history_messages,
        summary_max_chars=settings.summary_max_chars,
    )
    activity_logger = ActivityLogger(project_context.profile.log_file)
    inventory = _build_inventory(settings, project_context, refresh=refresh_inventory)
    # Graph layer (perezoso): se crea el contenedor sin construir el grafo todavia
    # (build_from_inventory NO se ejecuta aqui para no anadir latencia al arranque
    # ni cargar la suite de tests). Hasta que se construya, is_ready()==False y el
    # pipeline cae al BFS lexico. El build en background + dirty-tracking es Sprint 4.
    code_graph = build_code_graph(load_graph_config(), inventory)
    patch_record_store = PatchRecordStore.for_data_dir(project_context.profile.data_dir)
    # GAP-NEXO-004: store opt-in de snapshots para restore gated. Default OFF
    # (NEXO_PATCH_SNAPSHOTS=1 para habilitar) porque persiste pre-images byte-exactos
    # localmente. None -> restore persistente no disponible (honesto).
    patch_snapshot_store = (
        PatchSnapshotStore.for_data_dir(project_context.profile.data_dir) if patch_snapshots_enabled() else None
    )
    patcher = RepoPatcher(
        project_context,
        record_store=patch_record_store,
        risk_profile=settings.risk_profile,
        code_graph=code_graph,
        snapshot_store=patch_snapshot_store,
    )
    validator = ResponseValidator(
        project_context=project_context,
        inventory=inventory,
        patcher=patcher,
    )
    learning_engine = LearningEngine(
        project_context=project_context,
        inventory=inventory,
    )
    context_drift = ContextDriftDetector(project_context)
    shell_runner = SafeShellRunner(
        project_root=project_context.profile.root_path,
        timeout_seconds=settings.command_timeout_seconds,
        risk_profile=settings.risk_profile,
    )
    event_bus = EventBus.for_data_dir(project_context.profile.data_dir)
    # Sync incremental del grafo: evento real `patch_applied` + fallback directo en
    # RepoPatcher.apply() para rutas manuales que no pasan por AgentRuntime. La segunda
    # actualizacion es no-op por content_hash.
    if code_graph is not None:
        event_bus.subscribe("patch_applied", _make_graph_dirty_tracker(code_graph))
    tool_evidence_ledger = ToolEvidenceLedger.for_data_dir(project_context.profile.data_dir, event_bus=event_bus)
    operational_memory = OperationalMemory.for_data_dir(project_context.profile.data_dir)
    user_config_manager = UserConfigManager.default()
    model_parts = _build_model_runtime(settings, project_context, conversation_scope_store)
    # Construido una sola vez y compartido por el runtime autónomo (ActionExecutor)
    # y la capa de análisis (AnalysisServices), para que ambos usen ranking semántico
    # en lugar de léxico degradado (M1).
    embedding_store = LocalEmbeddingStore(
        embeddings_dir=project_context.profile.embeddings_dir,
        cache_dir=project_context.profile.models_dir,
        model_name=settings.embedding_model_name,
        enabled=settings.embeddings_enabled,
        max_chars=settings.max_embedding_chars,
        allow_download=settings.embedding_allow_download
        and settings.model_privacy_mode.strip().lower() != "privacy_strict",
    )
    permission_scope_resolver = FilesystemScopeResolver(project_context, conversation_scope)
    agent_runtime = AgentRuntime.for_project(
        project_root=project_context.profile.root_path,
        data_dir=project_context.profile.data_dir,
        event_bus=event_bus,
        operational_memory=operational_memory,
        code_graph=code_graph,
        action_executor=ActionExecutor(
            project_context=project_context,
            inventory=inventory,
            shell_runner=shell_runner,
            patcher=patcher,
            tool_evidence_ledger=tool_evidence_ledger,
            embedding_store=embedding_store,
            # Capa LSP one-shot (Pyright) para la accion run_lsp_check: diagnostico
            # estructurado antes/durante el patch, con skip honesto si falta el server.
            # Informe #25 1.2: hereda perfil de riesgo/aislamiento del runner.
            lsp_manager=LspManager(
                project_context.profile.root_path,
                risk_policy=getattr(shell_runner, "risk_policy", None),
                isolation=known_isolation(shell_runner),
                code_graph=code_graph,
            ),
            permission_scope_resolver=permission_scope_resolver,
            max_read_chars=settings.max_file_read_chars,
            max_output_chars=settings.max_command_output_chars,
        ),
    )
    # NX-21: resume_jobs() reconcilia jobs huerfanos y ESCRIBE checkpoints; un
    # comando de solo-consulta (nexo status) no debe mutar jobs. resume_jobs=False
    # construye el engine sin esa reconciliacion.
    if resume_jobs:
        agent_runtime.resume_jobs()

    engine = engine_cls(
        settings=settings,
        project_context=project_context,
        activity_logger=activity_logger,
        conversation_scope=conversation_scope,
        conversation_scope_store=conversation_scope_store,
        models=ModelServices(
            client=model_parts.client,
            model_registry=model_parts.registry,
            prompt_composer=PromptComposer(
                base_prompt=settings.system_prompt,
                project_name=project_context.profile.project_name,
                project_root=project_context.profile.root_path,
                inventory=inventory,
            ),
            strategy_selector=StrategySelector(),
            user_config_manager=user_config_manager,
            model_config_manager=model_parts.manager,
            provider_registry=model_parts.providers,
            model_selection_policy=model_parts.selection_policy,
        ),
        analysis=AnalysisServices(
            inventory=inventory,
            patcher=patcher,
            pipeline=AgentPipeline(
                project_context=project_context,
                inventory=inventory,
                activity_logger=activity_logger,
                context_drift=context_drift,
                deep_analysis_timeout_seconds=settings.deep_analysis_timeout_seconds,
                tool_evidence_ledger=tool_evidence_ledger,
                code_graph=code_graph,
            ),
            validator=validator,
            review_agent=ReviewAgent(validator=validator),
            embedding_store=embedding_store,
            context_drift=context_drift,
            replay_engine=TaskReplayEngine(),
            code_graph=code_graph,
        ),
        memory_services=MemoryServices(
            session=session_artifacts.session,
            memory_store=session_artifacts.memory_store,
            reflection_store=session_artifacts.reflection_store,
            workflow_store=session_artifacts.workflow_store,
            learning_engine=learning_engine,
            learning_runtime=LearningRuntime(
                learning_engine=learning_engine,
                project_context=project_context,
                memory_store=session_artifacts.memory_store,
                reflection_store=session_artifacts.reflection_store,
                workflow_store=session_artifacts.workflow_store,
                meta_reflector=MetaReflector(
                    inventory=inventory,
                    target_file=project_context.profile.meta_reflection_file,
                ),
                dream_scheduler=DreamScheduler(
                    turn_interval=settings.dream_interval_turns,
                    interval_seconds=settings.dream_interval_seconds,
                    min_turns_before_idle=settings.dream_min_turns_before_idle,
                ),
                code_graph=code_graph,
            ),
            operational_memory=operational_memory,
        ),
        runtime_services=RuntimeServices(
            command_handler=LocalCommandHandler.discover(
                project_context.profile.root_path,
                explicit_specs=settings.command_plugin_specs,
                load_workspace_plugins=settings.command_workspace_plugins_enabled,
            ),
            shell_runner=shell_runner,
            safety_monitor=SafetyMonitor(patcher.risk_policy),
            event_bus=event_bus,
            agent_runtime=agent_runtime,
            tool_evidence_ledger=tool_evidence_ledger,
        ),
    )
    from nexo.mcp_runtime import install_mcp_runtime

    # Ola 5F: los servidores MCP externos heredan el perfil de riesgo y el tier
    # del runner (mismo patron que LspManager), para lanzarse aislados en untrusted.
    install_mcp_runtime(
        engine,
        risk_policy=getattr(shell_runner, "risk_policy", None),
        isolation=known_isolation(shell_runner),
    )
    for load_error in engine.command_handler.load_errors:
        engine.activity_logger.warning(load_error)
    engine._restore_pending_approval_after_restart()
    engine._refresh_learning_profile(force=True)
    return engine
