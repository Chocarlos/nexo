"""U6: el algoritmo de transición es único y la delegación no cambió comportamiento.

`jobs.can_transition` y `mission_state.can_transition_unified` ahora delegan en
`chatbot.state_transitions.transition_allowed`. Estos tests fijan que el
comportamiento observable de ambas máquinas es idéntico a su tabla declarada.
"""

from __future__ import annotations

from nexo.jobs import ACTIVE_JOB_STATUSES, VALID_JOB_TRANSITIONS, JobStatus, can_transition
from nexo.mission_state import (
    ACTIVE_UNIFIED_STATES,
    TERMINAL_UNIFIED_STATES,
    VALID_UNIFIED_TRANSITIONS,
    UnifiedMissionState,
    can_transition_unified,
)
from nexo.state_transitions import transition_allowed


def test_transition_allowed_core_rules() -> None:
    table = {"a": {"b"}, "b": set(), "cancelled": set()}
    active = {"a"}
    # Transición declarada.
    assert transition_allowed("a", "b", transitions=table, active_statuses=active) is True
    # No declarada.
    assert transition_allowed("a", "a", transitions=table, active_statuses=active) is False
    # self permitido solo con allow_self.
    assert transition_allowed("a", "a", transitions=table, active_statuses=active, allow_self=True) is True
    # cancelar desde estado activo siempre vale.
    assert transition_allowed("a", "cancelled", transitions=table, active_statuses=active) is True
    # cancelar desde estado NO activo respeta la tabla.
    assert transition_allowed("b", "cancelled", transitions=table, active_statuses=active) is False


def test_jobs_can_transition_matches_declared_table() -> None:
    statuses = [s.value for s in JobStatus]
    for src in statuses:
        for dst in statuses:
            expected = (dst == JobStatus.CANCELLED.value and src in ACTIVE_JOB_STATUSES) or (
                dst in VALID_JOB_TRANSITIONS[src]
            )
            assert can_transition(src, dst) is expected, f"{src}->{dst}"
    # jobs NO permite self->self (salvo que esté en la tabla, que no lo está).
    assert can_transition(JobStatus.RUNNING.value, JobStatus.RUNNING.value) is False


def test_unified_can_transition_matches_declared_table() -> None:
    statuses = [s.value for s in UnifiedMissionState]
    for src in statuses:
        for dst in statuses:
            expected = (
                src == dst
                or (dst == UnifiedMissionState.CANCELLED.value and src in ACTIVE_UNIFIED_STATES)
                or (dst in VALID_UNIFIED_TRANSITIONS[src])
            )
            assert can_transition_unified(src, dst) is expected, f"{src}->{dst}"


def test_unified_resolves_legacy_aliases_and_self() -> None:
    # "executing" -> running; running->validating es válido.
    assert can_transition_unified("executing", "validating") is True
    # self->self idempotente en la capa de misión.
    assert can_transition_unified("running", "running") is True
    # partially_completed -> blocked (alias) desde un estado activo.
    assert can_transition_unified("running", "partially_completed") is True


def test_shared_terminal_states_are_consistent() -> None:
    # failed/completed/cancelled son terminales en ambas máquinas (sin salidas).
    for terminal in (JobStatus.FAILED.value, JobStatus.COMPLETED.value, JobStatus.CANCELLED.value):
        assert VALID_JOB_TRANSITIONS[terminal] == set()
        assert terminal in TERMINAL_UNIFIED_STATES
