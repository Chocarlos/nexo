from __future__ import annotations

from typing import TYPE_CHECKING

from nexo.contracts import TaskRuntimeState


class TurnStateMixin:
    if TYPE_CHECKING:  # pragma: no cover
        # Miembros aportados por la clase host concreta (ResponseCycle).
        _last_task_state: TaskRuntimeState | None

    def _set_task_state(
        self,
        base_state: TaskRuntimeState | None,
        *,
        status: str,
        current_step: str,
        completed_steps: tuple[str, ...] | None = None,
        extra_dynamic_context: tuple[str, ...] = (),
        loop_iteration: int | None = None,
    ) -> None:
        seed = (
            base_state
            or self._last_task_state
            or TaskRuntimeState(
                status="running",
                current_step="interpret",
                loop_iteration=0,
            )
        )
        dynamic_context = list(seed.dynamic_context)
        for item in extra_dynamic_context:
            if item and item not in dynamic_context:
                dynamic_context.append(item)
        self._last_task_state = TaskRuntimeState(
            status=status,
            current_step=current_step,
            loop_iteration=seed.loop_iteration if loop_iteration is None else loop_iteration,
            read_paths=seed.read_paths,
            completed_steps=completed_steps or seed.completed_steps,
            subtasks=seed.subtasks,
            dynamic_context=tuple(dynamic_context),
        )
