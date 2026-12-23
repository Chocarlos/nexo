from __future__ import annotations

from collections.abc import Callable

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.context_virtualizer import ContextVirtualizer
from nexo.contracts import TaskRuntimeState
from nexo.deep_investigation import run_adversarial_review
from nexo.embeddings import LocalEmbeddingStore
from nexo.learning_runtime import LearningRuntime
from nexo.memory import ConversationMemory
from nexo.model_caller import ModelCaller
from nexo.patcher import RepoPatcher
from nexo.pipeline import AgentPipeline
from nexo.prompting import PromptComposer
from nexo.response_cycle_flow import ResponseCycleExecutionMixin
from nexo.response_cycle_result import ResponseCycleResult
from nexo.review_agent import ReviewAgent
from nexo.safety_monitor import SafetyMonitor
from nexo.strategy import StrategySelector
from nexo.tool_evidence import ToolEvidenceLedger
from nexo.turn_context_flow import TurnContextFlowMixin
from nexo.turn_model_flow import TurnModelFlowMixin
from nexo.turn_state import TurnStateMixin
from nexo.validator import ResponseValidator

# ResponseCycleResult se re-exporta desde su modulo hoja (NX-16): la ruta publica
# nexo.response_cycle.ResponseCycleResult se conserva sin la inyeccion fragil.
# run_adversarial_review se re-exporta porque ResponseCycleExecutionMixin lo
# resuelve por getattr(nexo.response_cycle, "run_adversarial_review") y los
# tests lo parchean ahi; __all__ evita que el linter lo elimine.
__all__ = ["ResponseCycle", "ResponseCycleResult", "run_adversarial_review"]


class ResponseCycle(ResponseCycleExecutionMixin, TurnModelFlowMixin, TurnContextFlowMixin, TurnStateMixin):
    def __init__(
        self,
        *,
        settings: Settings,
        memory: ConversationMemory,
        inventory,
        embedding_store: LocalEmbeddingStore,
        activity_logger: ActivityLogger,
        pipeline: AgentPipeline,
        validator: ResponseValidator,
        review_agent: ReviewAgent,
        patcher: RepoPatcher,
        prompt_composer: PromptComposer,
        model_caller: ModelCaller,
        learning_runtime: LearningRuntime,
        strategy_selector: StrategySelector,
        maybe_run_dream_cycle: Callable[[], bool],
        dream_context_getter: Callable[[], str],
        looks_like_error_trace: Callable[[str], bool],
        looks_like_fix_request: Callable[[str], bool],
        looks_like_generate_request: Callable[[str], bool],
        safety_monitor: SafetyMonitor,
        code_graph: object | None = None,
        tool_evidence_ledger: ToolEvidenceLedger | None = None,
        tool_registry: object | None = None,
        subagent_dispatch: Callable[..., dict | None] | None = None,
    ) -> None:
        self.settings = settings
        self.memory = memory
        self.inventory = inventory
        self.embedding_store = embedding_store
        self.activity_logger = activity_logger
        self.pipeline = pipeline
        self.validator = validator
        self.review_agent = review_agent
        self.patcher = patcher
        self.prompt_composer = prompt_composer
        self.model_caller = model_caller
        self.learning_runtime = learning_runtime
        self.strategy_selector = strategy_selector
        self.maybe_run_dream_cycle = maybe_run_dream_cycle
        self.dream_context_getter = dream_context_getter
        self.looks_like_error_trace = looks_like_error_trace
        self.looks_like_fix_request = looks_like_fix_request
        self.looks_like_generate_request = looks_like_generate_request
        self.safety_monitor = safety_monitor
        self.code_graph = code_graph
        self.tool_evidence_ledger = tool_evidence_ledger
        # Ola C2: registro de tools del engine para el loop del turno (None en
        # construcciones de test sin tools: el turno usa el camino unico).
        self.tool_registry = tool_registry
        self.subagent_dispatch = subagent_dispatch
        self.current_job_id = ""
        self.current_mission_id = ""
        self._last_model_alias_used = ""
        self._model_notice = ""
        self._last_task_state: TaskRuntimeState | None = None
        self._last_prompt_prefix_hash = ""
        self._last_prompt_prefix_stable = False
        self.context_virtualizer = ContextVirtualizer()
