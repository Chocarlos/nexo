from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nexo.contracts import PendingPlan, PipelineSubtask, ProgressUpdate, StrategyDecision, TaskRuntimeState

if TYPE_CHECKING:
    from nexo.deep_investigation import EvidenceLedger
    from nexo.learning import LearningProfile


@dataclass(frozen=True)
class PipelineInterpretation:
    raw_query: str
    effective_query: str
    kind: str
    target_paths: tuple[str, ...]
    reference_paths: tuple[str, ...]
    output_paths: tuple[str, ...]
    expects_patch: bool


@dataclass(frozen=True)
class PipelinePlan:
    steps: tuple[str, ...]
    read_targets: tuple[str, ...]
    subtasks: tuple[PipelineSubtask, ...]
    response_contract: str
    should_validate: bool
    needs_deep_analysis: bool = False


@dataclass(frozen=True)
class GatheredFile:
    path: str
    content: str


@dataclass(frozen=True)
class PipelineRun:
    interpretation: PipelineInterpretation
    plan: PipelinePlan
    gathered_files: tuple[GatheredFile, ...]
    gathered_context: str
    strategy_decision: StrategyDecision | None = None
    executed_read_targets: tuple[str, ...] = ()
    execution_notes: tuple[str, ...] = ()
    strategy_summary: str = ""
    progress_updates: tuple[ProgressUpdate, ...] = ()
    task_state: TaskRuntimeState = TaskRuntimeState(status="idle", current_step="", loop_iteration=0)
    pending_plan: PendingPlan | None = None
    deep_analysis_context: str = ""
    dependency_depth_reached: int = 0
    files_per_depth: tuple[tuple[str, ...], ...] = ()
    evidence_ledger: EvidenceLedger | None = None

    def reasoning_phase_summary(self) -> str:
        files_by_depth = []
        for index, paths in enumerate(self.files_per_depth):
            if not paths:
                continue
            files_by_depth.append(f"nivel {index}: {', '.join(paths[:4])}")
        execution_excerpt = list(self.execution_notes[:3])
        if len(self.execution_notes) > 6:
            execution_excerpt.append(f"... ({len(self.execution_notes) - 6} nota(s) omitida(s))")
        if len(self.execution_notes) > 3:
            execution_excerpt.extend(self.execution_notes[-3:])
        files_line = "; ".join(files_by_depth) or "sin lecturas expandidas"
        strategy_line = self.strategy_summary or "sin estrategia dinamica adicional"
        notes_line = " | ".join(dict.fromkeys(execution_excerpt)) or "sin notas adicionales"
        rendered = "\n".join(
            [
                f"Interpretacion: {self.interpretation.kind} -> {self.interpretation.effective_query[:220]}",
                f"Archivos leidos: {files_line}",
                f"Estrategia: {strategy_line}",
                f"Iteraciones completadas: {self.task_state.loop_iteration} (profundidad={self.dependency_depth_reached}); notas: {notes_line}",
                (
                    "Ledger: " + self.evidence_ledger.render_context(max_items=3)
                    if self.evidence_ledger is not None
                    else "Ledger: no aplica"
                ),
            ]
        )
        if len(rendered) > 2400:
            return rendered[:2400] + "\n[reasoning_phase truncado]"
        return rendered


@dataclass(frozen=True)
class ExecutionResult:
    gathered: tuple[GatheredFile, ...]
    executed_read_targets: tuple[str, ...]
    execution_notes: tuple[str, ...]
    iterations: int
    strategy_summary: str = ""
    progress_updates: tuple[ProgressUpdate, ...] = ()
    deep_analysis_context: str = ""
    dependency_depth_reached: int = 0
    files_per_depth: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class PipelineExecutionContext:
    interpretation: PipelineInterpretation
    plan: PipelinePlan
    gathered_files: tuple[GatheredFile, ...]
    max_file_chars: int
    strategy: StrategyDecision | None
    max_iterations: int
    max_depth: int
    max_files: int
    learning_profile: LearningProfile | None
    conditional_max_depth: int = 0
    max_evidence_items: int = 12
    early_stop_confidence: float = 1.01
    evidence_ledger: EvidenceLedger | None = None


@dataclass(frozen=True)
class BFSResult:
    gathered: tuple[GatheredFile, ...]
    executed_read_targets: tuple[str, ...]
    execution_notes: tuple[str, ...]
    iterations: int
    strategy_summary: str
    progress_updates: tuple[ProgressUpdate, ...]
    deep_analysis_context: str
    dependency_depth_reached: int
    files_per_depth: tuple[tuple[str, ...], ...]

    def to_execution_result(self) -> ExecutionResult:
        return ExecutionResult(
            gathered=self.gathered,
            executed_read_targets=self.executed_read_targets,
            execution_notes=self.execution_notes,
            iterations=self.iterations,
            strategy_summary=self.strategy_summary,
            progress_updates=self.progress_updates,
            deep_analysis_context=self.deep_analysis_context,
            dependency_depth_reached=self.dependency_depth_reached,
            files_per_depth=self.files_per_depth,
        )
