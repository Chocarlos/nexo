from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from nexo.activity import ActivityLogger
from nexo.inventory import ProjectInventory
from nexo.path_resolver import PathResolver
from nexo.pipeline_flow import (
    AUTO_DEEP_ANALYSIS_KINDS,
    DEEP_ANALYSIS_CACHE_SECONDS,
    DEEP_ANALYSIS_CONTEXT_CHARS,
    PipelineExecutionMixin,
)
from nexo.pipeline_types import (
    GatheredFile,
    PipelineInterpretation,
    PipelinePlan,
    PipelineRun,
)
from nexo.plan_engine import PlanEngine
from nexo.project_context import ProjectContextManager
from nexo.tool_evidence import ToolEvidenceLedger

if TYPE_CHECKING:
    from nexo.code_graph import CodeKnowledgeGraph
    from nexo.context_drift import ContextDriftDetector

# Re-exportados para el resto del paquete (que importa desde nexo.pipeline).
# ThreadPoolExecutor se accede como nexo.pipeline.ThreadPoolExecutor desde
# pipeline_flow (y los tests lo parchean ahi). Listados en __all__ para que el
# linter no los trate como imports sin uso local.
__all__ = [
    "AUTO_DEEP_ANALYSIS_KINDS",
    "DEEP_ANALYSIS_CACHE_SECONDS",
    "DEEP_ANALYSIS_CONTEXT_CHARS",
    "AgentPipeline",
    "GatheredFile",
    "PipelineInterpretation",
    "PipelinePlan",
    "PipelineRun",
    "ThreadPoolExecutor",
]


class AgentPipeline(PipelineExecutionMixin):
    def __init__(
        self,
        *,
        project_context: ProjectContextManager,
        inventory: ProjectInventory,
        activity_logger: ActivityLogger,
        context_drift: ContextDriftDetector | None = None,
        deep_analysis_timeout_seconds: int = 6,
        tool_evidence_ledger: ToolEvidenceLedger | None = None,
        code_graph: CodeKnowledgeGraph | None = None,
    ) -> None:
        self.project_context = project_context
        self.inventory = inventory
        self.activity_logger = activity_logger
        self.context_drift = context_drift
        self.deep_analysis_timeout_seconds = max(0, deep_analysis_timeout_seconds)
        self.tool_evidence_ledger = tool_evidence_ledger
        # Graph layer opcional (vista A). None o no construido -> fallback a BFS.
        self.code_graph = code_graph
        self.current_job_id = ""
        self.current_mission_id = ""
        self.path_resolver = PathResolver(inventory=self.inventory, project_context=self.project_context)
        self.plan_engine = PlanEngine(activity_logger=self.activity_logger)
        self._read_cache: dict[tuple[str, int, int], GatheredFile] = {}
        self._deep_analysis_cache: tuple[float, str] | None = None
