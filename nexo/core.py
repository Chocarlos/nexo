from __future__ import annotations

from dataclasses import dataclass, field

from nexo.activity import ActivityLogger
from nexo.agent_loop import AgentLoop
from nexo.agent_runtime import AgentRuntime
from nexo.autonomy import MissionController
from nexo.code_graph import CodeKnowledgeGraph
from nexo.commands import LocalCommandHandler
from nexo.config import Settings
from nexo.context_drift import ContextDriftDetector
from nexo.contracts import PendingPlan, TaskRuntimeState
from nexo.conversation_scope import ConversationScope, ConversationScopeStore
from nexo.embeddings import LocalEmbeddingStore
from nexo.engine_creation import EngineCreationMixin
from nexo.engine_services import AnalysisServices, MemoryServices, ModelServices, RuntimeServices
from nexo.event_bus import EventBus
from nexo.exchange_recorder import ExchangeRecorder
from nexo.filesystem_scope import FilesystemScopeResolver
from nexo.intent_classifier import IntentClassifier
from nexo.inventory import ProjectInventory
from nexo.learning import LearningEngine, LearningProfile
from nexo.learning_runtime import LearningRuntime
from nexo.llm_providers.factory import ProviderRegistry
from nexo.memory import ConversationMemory
from nexo.model_caller import ModelCaller
from nexo.model_config_manager import ModelConfigManager
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import ModelRegistry
from nexo.ollama_client import OllamaClient
from nexo.operational_memory import OperationalMemory
from nexo.patcher import PendingPatch, RepoPatcher
from nexo.pipeline import AgentPipeline, PipelineRun
from nexo.post_patch import PostPatchVerifier
from nexo.project_context import ProjectContextManager
from nexo.prompting import PromptComposer
from nexo.provider_attachments import build_attachment_delivery_port
from nexo.replay import TaskReplayEngine
from nexo.response_cycle import ResponseCycle
from nexo.review_agent import ReviewAgent
from nexo.router import TaskRouter
from nexo.safety_monitor import SafetyMonitor
from nexo.session import SessionManager
from nexo.shell_runner import PendingAction, SafeShellRunner
from nexo.storage import JsonlStore
from nexo.strategy import StrategySelector
from nexo.tool_evidence import OperationalClaimGuard, ToolEvidenceLedger
from nexo.tool_web_specs import WebToolsService
from nexo.tools import AgentToolRegistry
from nexo.turn_coordinator import TURN_METHODS, TurnCoordinator
from nexo.user_config import UserConfigManager
from nexo.validator import ResponseValidator

# TaskRouter y AgentLoop se exponen a nivel de modulo porque los tests parchean
# `nexo.core.TaskRouter` / `nexo.core.AgentLoop`; listados en __all__ para
# que el linter no los elimine como imports sin uso local.
__all__ = ["ChatbotEngine", "TaskRouter", "AgentLoop"]


@dataclass
class ChatbotEngine(EngineCreationMixin):
    settings: Settings
    project_context: ProjectContextManager
    activity_logger: ActivityLogger
    models: ModelServices
    analysis: AnalysisServices
    memory_services: MemoryServices
    runtime_services: RuntimeServices
    conversation_scope: ConversationScope | None = None
    conversation_scope_store: ConversationScopeStore | None = field(default=None, repr=False)
    model_caller: ModelCaller = field(init=False, repr=False)
    response_cycle: ResponseCycle = field(init=False, repr=False)
    exchange_recorder: ExchangeRecorder = field(init=False, repr=False)
    intent_classifier: IntentClassifier = field(init=False, repr=False)
    tool_registry: AgentToolRegistry = field(init=False, repr=False)
    mission_controller: MissionController = field(init=False, repr=False)
    operational_claim_guard: OperationalClaimGuard = field(init=False, repr=False)
    last_pipeline_run: PipelineRun | None = field(default=None, init=False, repr=False)

    # --- Compatibilidad: acceso plano delegando en los sub-contenedores -------
    # Mantiene `engine.inventory`, `engine.agent_runtime`, ... sin cambiar
    # call-sites ni tests. Solo llevan setter los campos reasignados de forma
    # individual fuera del swap completo de contenedores (ver _adopt_project_engine).
    @property
    def client(self) -> OllamaClient:
        return self.models.client

    @property
    def prompt_composer(self) -> PromptComposer:
        return self.models.prompt_composer

    @property
    def strategy_selector(self) -> StrategySelector:
        return self.models.strategy_selector

    @property
    def user_config_manager(self) -> UserConfigManager | None:
        return self.models.user_config_manager

    @property
    def model_config_manager(self) -> ModelConfigManager | None:
        return self.models.model_config_manager

    @property
    def model_registry(self) -> ModelRegistry:
        return self.models.model_registry

    @model_registry.setter
    def model_registry(self, value: ModelRegistry) -> None:
        self.models.model_registry = value

    @property
    def provider_registry(self) -> ProviderRegistry | None:
        return self.models.provider_registry

    @provider_registry.setter
    def provider_registry(self, value: ProviderRegistry | None) -> None:
        self.models.provider_registry = value

    @property
    def model_selection_policy(self) -> ModelSelectionPolicy | None:
        return self.models.model_selection_policy

    @model_selection_policy.setter
    def model_selection_policy(self, value: ModelSelectionPolicy | None) -> None:
        self.models.model_selection_policy = value

    @property
    def inventory(self) -> ProjectInventory:
        return self.analysis.inventory

    @property
    def code_graph(self) -> CodeKnowledgeGraph | None:
        """Graph layer opcional (vista A/C/B). None si esta deshabilitado.

        Acceso plano de fachada (``engine.code_graph``); siempre con fallback, asi
        que los call-sites comprueban ``is_ready()`` antes de usarlo.
        """
        return self.analysis.code_graph

    @property
    def patcher(self) -> RepoPatcher:
        return self.analysis.patcher

    @property
    def pipeline(self) -> AgentPipeline:
        return self.analysis.pipeline

    @property
    def validator(self) -> ResponseValidator:
        return self.analysis.validator

    @property
    def review_agent(self) -> ReviewAgent:
        return self.analysis.review_agent

    @property
    def embedding_store(self) -> LocalEmbeddingStore:
        return self.analysis.embedding_store

    @property
    def context_drift(self) -> ContextDriftDetector:
        return self.analysis.context_drift

    @property
    def replay_engine(self) -> TaskReplayEngine:
        return self.analysis.replay_engine

    @property
    def session(self) -> SessionManager:
        return self.memory_services.session

    @property
    def memory_store(self) -> JsonlStore:
        return self.memory_services.memory_store

    @property
    def reflection_store(self) -> JsonlStore:
        return self.memory_services.reflection_store

    @property
    def workflow_store(self) -> JsonlStore:
        return self.memory_services.workflow_store

    @property
    def learning_engine(self) -> LearningEngine:
        return self.memory_services.learning_engine

    @property
    def learning_runtime(self) -> LearningRuntime:
        return self.memory_services.learning_runtime

    @property
    def operational_memory(self) -> OperationalMemory:
        return self.memory_services.operational_memory

    @property
    def command_handler(self) -> LocalCommandHandler:
        return self.runtime_services.command_handler

    @property
    def shell_runner(self) -> SafeShellRunner:
        return self.runtime_services.shell_runner

    @property
    def safety_monitor(self) -> SafetyMonitor:
        return self.runtime_services.safety_monitor

    @property
    def event_bus(self) -> EventBus:
        return self.runtime_services.event_bus

    @property
    def agent_runtime(self) -> AgentRuntime:
        return self.runtime_services.agent_runtime

    @agent_runtime.setter
    def agent_runtime(self, value: AgentRuntime) -> None:
        self.runtime_services.agent_runtime = value

    @property
    def tool_evidence_ledger(self) -> ToolEvidenceLedger | None:
        return self.runtime_services.tool_evidence_ledger

    @tool_evidence_ledger.setter
    def tool_evidence_ledger(self, value: ToolEvidenceLedger | None) -> None:
        self.runtime_services.tool_evidence_ledger = value

    def __getattr__(self, name: str):
        # El engine es contenedor + fachada: delega la orquestacion del turno al
        # TurnCoordinator. Solo se delegan los nombres de metodo de los mixins
        # (TURN_METHODS); cualquier otro atributo ausente es un error real y se
        # evita asi la recursion entre los __getattr__ del engine y el coordinador.
        if name in TURN_METHODS:
            coordinator = self.__dict__.get("turn_coordinator")
            if coordinator is not None:
                return getattr(coordinator, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __post_init__(self) -> None:
        # El coordinador del turno debe existir antes de cablear callbacks que
        # referencian metodos de turno (response_cycle, exchange_recorder).
        self.turn_coordinator = TurnCoordinator(self)
        if self.tool_evidence_ledger is None:
            self.tool_evidence_ledger = ToolEvidenceLedger.for_data_dir(
                self.project_context.profile.data_dir,
                event_bus=self.event_bus,
            )
        else:
            self.tool_evidence_ledger.attach_event_bus(self.event_bus)
        self.operational_claim_guard = OperationalClaimGuard()
        if hasattr(self.pipeline, "tool_evidence_ledger"):
            self.pipeline.tool_evidence_ledger = self.tool_evidence_ledger
        self.model_caller = ModelCaller(
            client=self.client,
            settings=self.settings,
            model_registry=self.model_registry,
            activity_logger=self.activity_logger,
            providers=self.provider_registry,
            selection_policy=self.model_selection_policy,
            attachment_port=build_attachment_delivery_port(self.conversation_scope_store),
        )
        self.provider_registry = self.model_caller.providers
        self.model_selection_policy = self.model_caller.selection_policy
        self.agent_runtime.configure_reasoning(
            model_caller=self.model_caller,
            inventory=self.inventory,
            activity_logger=self.activity_logger,
        )
        self.response_cycle = ResponseCycle(
            settings=self.settings,
            memory=self.memory,
            inventory=self.inventory,
            embedding_store=self.embedding_store,
            activity_logger=self.activity_logger,
            pipeline=self.pipeline,
            validator=self.validator,
            review_agent=self.review_agent,
            patcher=self.patcher,
            prompt_composer=self.prompt_composer,
            model_caller=self.model_caller,
            learning_runtime=self.learning_runtime,
            strategy_selector=self.strategy_selector,
            maybe_run_dream_cycle=lambda: self._maybe_run_dream_cycle(),
            dream_context_getter=lambda: self._dream_context(),
            looks_like_error_trace=self._looks_like_error_trace,
            looks_like_fix_request=self._looks_like_fix_request,
            looks_like_generate_request=self._looks_like_generate_request,
            safety_monitor=self.safety_monitor,
            code_graph=self.code_graph,
            tool_evidence_ledger=self.tool_evidence_ledger,
            subagent_dispatch=getattr(self.agent_runtime, "run_subagents_for_job", None),
        )
        self.exchange_recorder = ExchangeRecorder(
            session=self.session,
            memory_store=self.memory_store,
            learning_runtime=self.learning_runtime,
            project_id=self.project_context.profile.project_id,
            maybe_reflect=self._maybe_reflect,
            last_task_state_getter=lambda: self.last_task_state,
        )
        self.intent_classifier = IntentClassifier()
        action_executor = getattr(getattr(self.agent_runtime, "executor", None), "action_executor", None)
        permission_scope_resolver = getattr(action_executor, "permission_scope_resolver", None)
        if permission_scope_resolver is None:
            permission_scope_resolver = FilesystemScopeResolver(
                self.project_context,
                self.conversation_scope,
            )
        self.tool_registry = AgentToolRegistry(
            project_context=self.project_context,
            inventory=self.inventory,
            patcher=self.patcher,
            shell_runner=self.shell_runner,
            verifier=PostPatchVerifier(
                inventory=self.inventory,
                validator=self.validator,
                shell_runner=self.shell_runner,
                activity_logger=self.activity_logger,
            ),
            tool_evidence_ledger=self.tool_evidence_ledger,
            embedding_store=self.embedding_store,
            event_bus=self.event_bus,
            filesystem_scope_resolver=permission_scope_resolver,
            conversation_scope_store=self.conversation_scope_store,
            add_working_directory_callback=lambda path: self._add_working_directory(path),
            open_as_project_callback=lambda path: self._open_project(path),
            max_read_chars=self.settings.max_file_read_chars,
            max_output_chars=self.settings.max_command_output_chars,
            risk_profile=self.settings.risk_profile or "safe_auto",
            code_graph=self.code_graph,
            operational_memory=self.operational_memory,
            web_tools=WebToolsService.for_engine(self),
        )
        if action_executor is not None:
            action_executor.permission_scope_resolver = permission_scope_resolver
            action_executor.run_command_service = self.tool_registry.run_command_service
            action_executor.tool_registry = self.tool_registry
        # Ola C2: el ciclo del turno necesita el registry para el loop de tools;
        # se liga aqui porque la ResponseCycle se construyo antes (linea ~270)
        # y todavia no existia self.tool_registry.
        self.response_cycle.tool_registry = self.tool_registry
        self.model_caller.permission_scope_resolver = permission_scope_resolver
        self.mission_controller = MissionController(
            data_dir=self.project_context.profile.data_dir,
            tools=self.tool_registry,
            runtime=self.agent_runtime,
            activity_logger=self.activity_logger,
        )

    @property
    def memory(self) -> ConversationMemory:
        return self.session.memory

    @property
    def mode(self) -> str:
        return self.session.mode

    @mode.setter
    def mode(self, value: str) -> None:
        self.session.mode = value

    @property
    def active_context(self) -> str:
        return self.session.active_context

    @active_context.setter
    def active_context(self, value: str) -> None:
        self.session.active_context = value

    @property
    def turn_count(self) -> int:
        return self.session.turn_count

    @turn_count.setter
    def turn_count(self, value: int) -> None:
        self.session.turn_count = value

    @property
    def last_reflection_turn(self) -> int:
        return self.session.last_reflection_turn

    @last_reflection_turn.setter
    def last_reflection_turn(self, value: int) -> None:
        self.session.last_reflection_turn = value

    @property
    def last_dream_turn(self) -> int:
        return self.session.last_dream_turn

    @last_dream_turn.setter
    def last_dream_turn(self, value: int) -> None:
        self.session.last_dream_turn = value

    @property
    def last_dream_at(self) -> str:
        return self.session.last_dream_at

    @last_dream_at.setter
    def last_dream_at(self, value: str) -> None:
        self.session.last_dream_at = value

    @property
    def deep_analysis_enabled(self) -> bool:
        return self.session.deep_analysis_enabled

    @deep_analysis_enabled.setter
    def deep_analysis_enabled(self, value: bool) -> None:
        self.session.deep_analysis_enabled = value

    @property
    def pending_action(self) -> PendingAction | None:
        return self.session.pending_action

    @pending_action.setter
    def pending_action(self, value: PendingAction | None) -> None:
        self.session.pending_action = value

    @property
    def pending_patch(self) -> PendingPatch | None:
        return self.session.pending_patch

    @pending_patch.setter
    def pending_patch(self, value: PendingPatch | None) -> None:
        self.session.pending_patch = value

    @property
    def pending_plan(self) -> PendingPlan | None:
        return self.session.pending_plan

    @pending_plan.setter
    def pending_plan(self, value: PendingPlan | None) -> None:
        self.session.pending_plan = value

    @property
    def learning_context(self) -> str:
        return self.session.learning_context

    @learning_context.setter
    def learning_context(self, value: str) -> None:
        self.session.learning_context = value

    @property
    def learning_profile(self) -> LearningProfile:
        return self.session.learning_profile

    @learning_profile.setter
    def learning_profile(self, value: LearningProfile) -> None:
        self.session.learning_profile = value

    @property
    def last_model_alias_used(self) -> str:
        return self.session.last_model_alias_used

    @last_model_alias_used.setter
    def last_model_alias_used(self, value: str) -> None:
        self.session.last_model_alias_used = value

    @property
    def model_notice(self) -> str:
        return self.session.model_notice

    @model_notice.setter
    def model_notice(self, value: str) -> None:
        self.session.model_notice = value

    @property
    def last_task_state(self) -> TaskRuntimeState | None:
        return self.session.last_task_state

    @last_task_state.setter
    def last_task_state(self, value: TaskRuntimeState | None) -> None:
        self.session.last_task_state = value

    @property
    def patch_retry_count(self) -> int:
        return self.session.patch_retry_count

    @patch_retry_count.setter
    def patch_retry_count(self, value: int) -> None:
        self.session.patch_retry_count = value

    @property
    def show_reasoning(self) -> bool:
        return self.session.show_reasoning

    @show_reasoning.setter
    def show_reasoning(self, value: bool) -> None:
        self.session.show_reasoning = value

    @property
    def reasoning_effort_override(self) -> str:
        return self.session.reasoning_effort_override

    @reasoning_effort_override.setter
    def reasoning_effort_override(self, value: str) -> None:
        self.session.reasoning_effort_override = value
