from __future__ import annotations

from nexo.contracts import PipelineSubtask, TaskRuntimeState
from nexo.turn_state import TurnStateMixin


class _Host(TurnStateMixin):
    """Anfitrion minimo: el mixin solo depende de ``_last_task_state``."""

    def __init__(self, last: TaskRuntimeState | None = None) -> None:
        self._last_task_state: TaskRuntimeState | None = last


def test_set_state_seeds_defaults_when_no_base_or_previous() -> None:
    host = _Host()
    host._set_task_state(None, status="running", current_step="plan")
    state = host._last_task_state
    assert state is not None
    assert state.status == "running"
    assert state.current_step == "plan"
    # El seed por defecto arranca en loop_iteration 0.
    assert state.loop_iteration == 0
    assert state.completed_steps == ()


def test_set_state_uses_base_state_over_previous() -> None:
    previous = TaskRuntimeState(status="x", current_step="y", loop_iteration=9)
    base = TaskRuntimeState(
        status="running",
        current_step="gather",
        loop_iteration=3,
        read_paths=("a.py",),
        completed_steps=("interpret",),
    )
    host = _Host(previous)
    host._set_task_state(base, status="executing", current_step="execute")
    state = host._last_task_state
    assert state is not None
    assert state.loop_iteration == 3  # heredado del base, no del previous
    assert state.read_paths == ("a.py",)
    assert state.completed_steps == ("interpret",)  # heredado: no se pasó override


def test_set_state_falls_back_to_previous_when_no_base() -> None:
    previous = TaskRuntimeState(status="x", current_step="y", loop_iteration=5, read_paths=("z.py",))
    host = _Host(previous)
    host._set_task_state(None, status="validating", current_step="validate")
    state = host._last_task_state
    assert state is not None
    assert state.loop_iteration == 5
    assert state.read_paths == ("z.py",)


def test_set_state_loop_iteration_override_wins() -> None:
    base = TaskRuntimeState(status="running", current_step="plan", loop_iteration=2)
    host = _Host()
    host._set_task_state(base, status="running", current_step="execute", loop_iteration=7)
    assert host._last_task_state is not None
    assert host._last_task_state.loop_iteration == 7


def test_set_state_completed_steps_override_wins() -> None:
    base = TaskRuntimeState(
        status="running",
        current_step="plan",
        loop_iteration=0,
        completed_steps=("interpret",),
    )
    host = _Host()
    host._set_task_state(
        base,
        status="running",
        current_step="execute",
        completed_steps=("interpret", "plan"),
    )
    assert host._last_task_state is not None
    assert host._last_task_state.completed_steps == ("interpret", "plan")


def test_set_state_merges_extra_dynamic_context_without_duplicates() -> None:
    base = TaskRuntimeState(
        status="running",
        current_step="plan",
        loop_iteration=0,
        dynamic_context=("ctx-a",),
    )
    host = _Host()
    host._set_task_state(
        base,
        status="running",
        current_step="execute",
        extra_dynamic_context=("ctx-a", "ctx-b", "", "ctx-b"),
    )
    state = host._last_task_state
    assert state is not None
    # ctx-a no se duplica, los vacios se ignoran, ctx-b se añade una sola vez.
    assert state.dynamic_context == ("ctx-a", "ctx-b")


def test_set_state_preserves_subtasks_from_seed() -> None:
    subtask = PipelineSubtask(key="s1", objective="hacer algo")
    base = TaskRuntimeState(
        status="running",
        current_step="plan",
        loop_iteration=0,
        subtasks=(subtask,),
    )
    host = _Host()
    host._set_task_state(base, status="running", current_step="execute")
    assert host._last_task_state is not None
    assert host._last_task_state.subtasks == (subtask,)
