"""Payload de resultado del ciclo de respuesta (NX-16, modulo hoja).

Antes `ResponseCycleResult` se definia en `response_cycle.py` y se INYECTABA por
asignacion de atributo en `response_cycle_flow` (global post-import), un seam
fragil: si `response_cycle_flow` se importaba sin `response_cycle` antes, la
instanciacion en runtime daba NameError. Vive aqui, en un modulo hoja que solo
importa contratos ligeros (nunca `pipeline` pesado ni `response_cycle`), para
que ambos lo importen directamente sin ciclo ni inyeccion.
"""

from __future__ import annotations

from dataclasses import dataclass

from nexo.contracts import PendingPlan, TaskRuntimeState
from nexo.patcher import PendingPatch
from nexo.pipeline_types import PipelineRun
from nexo.validator import ValidationResult


@dataclass(frozen=True)
class ResponseCycleResult:
    response: str
    prompt_tokens: int
    nodes: tuple[str, ...]
    validation: ValidationResult | None
    pending_patch: PendingPatch | None
    pipeline_run: PipelineRun | None
    last_task_state: TaskRuntimeState | None
    last_model_alias_used: str
    model_notice: str
    pending_plan: PendingPlan | None = None
    budget_input_tokens: int = 0
    budget_reasoning_tokens: int = 0
    budget_output_tokens: int = 0
    prompt_prefix_hash: str = ""
    prompt_prefix_stable: bool = False
    context_windows: tuple[dict[str, object], ...] = ()
