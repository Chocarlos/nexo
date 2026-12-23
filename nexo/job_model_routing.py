from __future__ import annotations

from nexo.contracts import ReasoningEffort
from nexo.jobs import AgentJob

_KNOWN_ROUTE_HINTS = {"local_fast", "local_default", "local_cpp", "cloud_fallback"}

# Alias de modelo seleccionables por mision (composer / HTTP). Son los route hints
# de Nexo, no nombres de modelo del registry. `model_alias_for_job` valida contra ellos.
KNOWN_MODEL_ALIASES = frozenset(_KNOWN_ROUTE_HINTS)

# Mapa effort -> limite de pasos del loop reactivo del job. Lo consume
# JobExecutor._max_steps_for via artifacts["max_decision_steps"], asi el control de
# effort por mision tiene efecto REAL (mas effort = mas profundidad) sin tocar el
# runtime. Calibrado para el loop de ACCIONES del job (no el loop del chat, cuyos
# valores 1..6 serian demasiado cortos para leer/parchear/validar un repo).
_EFFORT_TO_MAX_STEPS = {
    ReasoningEffort.NONE: 2,
    ReasoningEffort.LOW: 4,
    ReasoningEffort.MEDIUM: 8,
    ReasoningEffort.HIGH: 12,
    ReasoningEffort.XHIGH: 16,
}


def effort_to_max_steps(effort: ReasoningEffort) -> int:
    return _EFFORT_TO_MAX_STEPS.get(effort, 8)


def model_alias_for_job(job: AgentJob, default_alias: str) -> str:
    artifacts = job.artifacts if isinstance(job.artifacts, dict) else {}
    for value in (
        artifacts.get("model_route_hint"),
        _orchestration_route_hint(artifacts),
        artifacts.get("model_alias"),
    ):
        alias = _clean_alias(value)
        if alias:
            return alias
    return default_alias


def _orchestration_route_hint(artifacts: dict[str, object]) -> object:
    orchestration = artifacts.get("agent_orchestration")
    if isinstance(orchestration, dict):
        return orchestration.get("model_route_hint")
    return ""


def _clean_alias(value: object) -> str:
    alias = str(value or "").strip()
    if alias in _KNOWN_ROUTE_HINTS:
        return alias
    return ""
