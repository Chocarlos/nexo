"""Sub-contenedores de colaboradores de ChatbotEngine.

Agrupan las ~30 dependencias inyectadas del engine por dominio para reducir la
superficie del constructor. `ChatbotEngine` mantiene acceso plano de
compatibilidad (`engine.inventory`, `engine.agent_runtime`, ...) via properties
que delegan en estos contenedores; ningun call-site ni test necesita cambiar.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexo.agent_runtime import AgentRuntime
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.commands import LocalCommandHandler
    from nexo.context_drift import ContextDriftDetector
    from nexo.embeddings import LocalEmbeddingStore
    from nexo.event_bus import EventBus
    from nexo.inventory import ProjectInventory
    from nexo.learning import LearningEngine
    from nexo.learning_runtime import LearningRuntime
    from nexo.llm_providers.factory import ProviderRegistry
    from nexo.model_config_manager import ModelConfigManager
    from nexo.model_selection import ModelSelectionPolicy
    from nexo.models import ModelRegistry
    from nexo.ollama_client import OllamaClient
    from nexo.operational_memory import OperationalMemory
    from nexo.patcher import RepoPatcher
    from nexo.pipeline import AgentPipeline
    from nexo.prompting import PromptComposer
    from nexo.replay import TaskReplayEngine
    from nexo.review_agent import ReviewAgent
    from nexo.safety_monitor import SafetyMonitor
    from nexo.session import SessionManager
    from nexo.shell_runner import SafeShellRunner
    from nexo.storage import JsonlStore
    from nexo.strategy import StrategySelector
    from nexo.tool_evidence import ToolEvidenceLedger
    from nexo.user_config import UserConfigManager
    from nexo.validator import ResponseValidator


@dataclass
class ModelServices:
    """Modelos, providers y composicion de prompts."""

    client: OllamaClient
    model_registry: ModelRegistry
    prompt_composer: PromptComposer
    strategy_selector: StrategySelector
    user_config_manager: UserConfigManager | None = None
    model_config_manager: ModelConfigManager | None = None
    provider_registry: ProviderRegistry | None = None
    model_selection_policy: ModelSelectionPolicy | None = None


@dataclass
class AnalysisServices:
    """Inventario, recuperacion, validacion y aplicacion de parches."""

    inventory: ProjectInventory
    patcher: RepoPatcher
    pipeline: AgentPipeline
    validator: ResponseValidator
    review_agent: ReviewAgent
    embedding_store: LocalEmbeddingStore
    context_drift: ContextDriftDetector
    replay_engine: TaskReplayEngine
    # Graph layer (opcional, con fallback): None si esta deshabilitado o networkx
    # ausente no es problema (cae a DictGraphBackend). El engine lo expone como
    # ``engine.code_graph``. Acelerador/guardia, nunca un bloqueante.
    code_graph: CodeKnowledgeGraph | None = None


@dataclass
class MemoryServices:
    """Sesion, almacenes persistentes y aprendizaje por proyecto."""

    session: SessionManager
    memory_store: JsonlStore
    reflection_store: JsonlStore
    workflow_store: JsonlStore
    learning_engine: LearningEngine
    learning_runtime: LearningRuntime
    operational_memory: OperationalMemory


@dataclass
class RuntimeServices:
    """Comandos, shell seguro, eventos y runtime agente persistente."""

    command_handler: LocalCommandHandler
    shell_runner: SafeShellRunner
    safety_monitor: SafetyMonitor
    event_bus: EventBus
    agent_runtime: AgentRuntime
    tool_evidence_ledger: ToolEvidenceLedger | None = None
