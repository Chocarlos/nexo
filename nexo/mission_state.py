from __future__ import annotations

from enum import Enum

from nexo.state_transitions import transition_allowed


class UnifiedMissionState(str, Enum):
    CREATED = "created"
    QUEUED = "queued"
    UNDERSTANDING = "understanding"
    PLANNING = "planning"
    GATHERING_CONTEXT = "gathering_context"
    RUNNING = "running"
    PATCHING = "patching"
    VALIDATING = "validating"
    REPAIRING = "repairing"
    AWAITING_APPROVAL = "awaiting_approval"
    PAUSED = "paused"
    BLOCKED = "blocked"
    FAILED = "failed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    @classmethod
    def from_value(cls, raw_value: object) -> UnifiedMissionState:
        normalized = str(raw_value or "").strip().lower()
        mapped = LEGACY_STATE_ALIASES.get(normalized, normalized)
        for state in cls:
            if state.value == mapped:
                return state
        raise ValueError(f"Estado agentic invalido: {raw_value!r}")


LEGACY_STATE_ALIASES: dict[str, str] = {
    "executing": UnifiedMissionState.RUNNING.value,
    "acting": UnifiedMissionState.RUNNING.value,
    "observing": UnifiedMissionState.RUNNING.value,
    "replanning": UnifiedMissionState.PLANNING.value,
    "awaiting_confirmation": UnifiedMissionState.AWAITING_APPROVAL.value,
    "partial": UnifiedMissionState.BLOCKED.value,
    "partially_completed": UnifiedMissionState.BLOCKED.value,
}


ACTIVE_UNIFIED_STATES = {
    UnifiedMissionState.CREATED.value,
    UnifiedMissionState.QUEUED.value,
    UnifiedMissionState.UNDERSTANDING.value,
    UnifiedMissionState.PLANNING.value,
    UnifiedMissionState.GATHERING_CONTEXT.value,
    UnifiedMissionState.RUNNING.value,
    UnifiedMissionState.PATCHING.value,
    UnifiedMissionState.VALIDATING.value,
    UnifiedMissionState.REPAIRING.value,
    UnifiedMissionState.AWAITING_APPROVAL.value,
    UnifiedMissionState.PAUSED.value,
    UnifiedMissionState.BLOCKED.value,
}


TERMINAL_UNIFIED_STATES = {
    UnifiedMissionState.FAILED.value,
    UnifiedMissionState.COMPLETED.value,
    UnifiedMissionState.CANCELLED.value,
}


VALID_UNIFIED_TRANSITIONS: dict[str, set[str]] = {
    UnifiedMissionState.CREATED.value: {
        UnifiedMissionState.QUEUED.value,
        UnifiedMissionState.UNDERSTANDING.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.QUEUED.value: {
        UnifiedMissionState.UNDERSTANDING.value,
        UnifiedMissionState.PLANNING.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.UNDERSTANDING.value: {
        UnifiedMissionState.PLANNING.value,
        UnifiedMissionState.GATHERING_CONTEXT.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.PLANNING.value: {
        UnifiedMissionState.GATHERING_CONTEXT.value,
        UnifiedMissionState.RUNNING.value,
        UnifiedMissionState.AWAITING_APPROVAL.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.GATHERING_CONTEXT.value: {
        UnifiedMissionState.RUNNING.value,
        UnifiedMissionState.PATCHING.value,
        UnifiedMissionState.VALIDATING.value,
        UnifiedMissionState.AWAITING_APPROVAL.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.RUNNING.value: {
        UnifiedMissionState.PATCHING.value,
        UnifiedMissionState.VALIDATING.value,
        UnifiedMissionState.REPAIRING.value,
        UnifiedMissionState.AWAITING_APPROVAL.value,
        UnifiedMissionState.PAUSED.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.FAILED.value,
        UnifiedMissionState.COMPLETED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.PATCHING.value: {
        UnifiedMissionState.VALIDATING.value,
        UnifiedMissionState.REPAIRING.value,
        UnifiedMissionState.AWAITING_APPROVAL.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.FAILED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.VALIDATING.value: {
        UnifiedMissionState.REPAIRING.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.FAILED.value,
        UnifiedMissionState.COMPLETED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.REPAIRING.value: {
        UnifiedMissionState.PATCHING.value,
        UnifiedMissionState.VALIDATING.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.FAILED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.AWAITING_APPROVAL.value: {
        UnifiedMissionState.RUNNING.value,
        UnifiedMissionState.PATCHING.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.PAUSED.value: {
        UnifiedMissionState.RUNNING.value,
        UnifiedMissionState.BLOCKED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.BLOCKED.value: {
        UnifiedMissionState.RUNNING.value,
        UnifiedMissionState.FAILED.value,
        UnifiedMissionState.CANCELLED.value,
    },
    UnifiedMissionState.FAILED.value: set(),
    UnifiedMissionState.COMPLETED.value: set(),
    UnifiedMissionState.CANCELLED.value: set(),
}


def normalize_agent_state(raw_value: object) -> str:
    return UnifiedMissionState.from_value(raw_value).value


def can_transition_unified(from_status: object, to_status: object) -> bool:
    source = normalize_agent_state(from_status)
    target = normalize_agent_state(to_status)
    # Mismo algoritmo único que jobs (ver nexo.state_transitions); la capa de
    # misión SÍ permite self→self (idempotencia de fase).
    return transition_allowed(
        source,
        target,
        transitions=VALID_UNIFIED_TRANSITIONS,
        active_statuses=ACTIVE_UNIFIED_STATES,
        allow_self=True,
        cancel_status=UnifiedMissionState.CANCELLED.value,
    )
