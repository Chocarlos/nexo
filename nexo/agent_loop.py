from __future__ import annotations

from dataclasses import dataclass

from nexo.actions import ActionRegistry, AgentExecutionContext
from nexo.contracts import (
    ActionResult,
    AgentAction,
    AgentGoal,
    AgentRuntimeState,
    AgentRuntimeStatus,
)
from nexo.patcher import PendingPatch
from nexo.planner import AgentPlanner
from nexo.redaction import redact_sensitive_text

TRACE_OUTPUT_LIMIT = 900
NO_PROGRESS_LIMIT = 2


@dataclass(frozen=True)
class AgentLoopResult:
    goal: AgentGoal
    final_state: AgentRuntimeState
    action_results: tuple[ActionResult, ...]
    gathered_context: str
    pending_patch: PendingPatch | None
    status: str


class AgentLoop:
    def __init__(
        self,
        *,
        planner: AgentPlanner | None = None,
        action_registry: ActionRegistry | None = None,
        max_iterations: int = 5,
    ) -> None:
        self.planner = planner or AgentPlanner()
        self.action_registry = action_registry or ActionRegistry()
        self.max_iterations = max(1, int(max_iterations or 5))

    def run(
        self,
        *,
        goal: AgentGoal,
        context: AgentExecutionContext,
        plan: tuple[AgentAction, ...] | None = None,
        state: AgentRuntimeState | None = None,
    ) -> AgentLoopResult:
        pending_plan = tuple(plan or ())
        if not pending_plan and state is None:
            pending_plan = self.planner.create_plan(goal)
        current = state or AgentRuntimeState(
            goal=goal,
            current_plan=pending_plan,
            pending_actions=pending_plan,
            confidence=0.55,
            status=AgentRuntimeStatus.PLANNING.value,
        )
        current = AgentRuntimeState(
            goal=current.goal or goal,
            current_plan=current.current_plan or pending_plan,
            completed_actions=current.completed_actions,
            pending_actions=current.pending_actions or pending_plan,
            observations=current.observations,
            blocked_reason=current.blocked_reason,
            confidence=current.confidence or 0.55,
            loop_iteration=current.loop_iteration,
            status=AgentRuntimeStatus.ACTING.value if (current.pending_actions or pending_plan) else current.status,
        )
        results: list[ActionResult] = list(current.observations)
        pending_patch: PendingPatch | None = self._patch_from_results(results)
        no_progress_count = 0
        last_fingerprint = self._fingerprint(current)

        while current.loop_iteration < self.max_iterations:
            if not current.pending_actions:
                if self._success_criteria_met(goal, current, pending_patch):
                    current = self._with_state(
                        current, status=AgentRuntimeStatus.COMPLETED.value, confidence=max(current.confidence, 0.8)
                    )
                    break
                revised = self.planner.revise_plan(goal, current, failed_result=results[-1] if results else None)
                if not revised:
                    current = self._with_state(
                        current,
                        status=AgentRuntimeStatus.BLOCKED.value,
                        blocked_reason="sin_acciones_para_continuar",
                        confidence=min(current.confidence, 0.3),
                    )
                    break
                current = self._with_state(
                    current,
                    status=AgentRuntimeStatus.REPLANNING.value,
                    current_plan=(*current.current_plan, *revised),
                    pending_actions=revised,
                    confidence=max(0.35, current.confidence - 0.05),
                )

            action = current.pending_actions[0]
            remaining = current.pending_actions[1:]
            if action.requires_confirmation:
                current = self._with_state(
                    current,
                    status=AgentRuntimeStatus.AWAITING_CONFIRMATION.value,
                    pending_actions=(action, *remaining),
                    blocked_reason="accion_requiere_confirmacion",
                )
                break

            result = self.action_registry.execute(action, context)
            results.append(result)
            completed_actions = (*current.completed_actions, action)
            pending_patch = self._patch_from_result(result) or pending_patch
            current = self._with_state(
                current,
                status=AgentRuntimeStatus.OBSERVING.value,
                completed_actions=completed_actions,
                pending_actions=remaining,
                observations=tuple(results),
                loop_iteration=current.loop_iteration + 1,
                confidence=self._next_confidence(current.confidence, result),
            )

            fingerprint = self._fingerprint(current)
            if fingerprint == last_fingerprint:
                no_progress_count += 1
            else:
                no_progress_count = 0
            last_fingerprint = fingerprint
            if no_progress_count >= NO_PROGRESS_LIMIT:
                current = self._with_state(
                    current,
                    status=AgentRuntimeStatus.BLOCKED.value,
                    blocked_reason="sin_avance_entre_iteraciones",
                )
                break

            if result.status == "blocked":
                if result.error == "requires_confirmation":
                    current = self._with_state(
                        current,
                        status=AgentRuntimeStatus.AWAITING_CONFIRMATION.value,
                        pending_actions=(action, *remaining),
                        blocked_reason="accion_requiere_confirmacion",
                    )
                else:
                    current = self._with_state(
                        current,
                        status=AgentRuntimeStatus.BLOCKED.value,
                        blocked_reason=result.error or "accion_bloqueada",
                    )
                break

            if result.status == "failed":
                revised = self.planner.revise_plan(goal, current, failed_result=result)
                if not revised:
                    current = self._with_state(
                        current,
                        status=AgentRuntimeStatus.BLOCKED.value,
                        blocked_reason=result.error or "accion_fallida",
                    )
                    break
                current = self._with_state(
                    current,
                    status=AgentRuntimeStatus.REPLANNING.value,
                    current_plan=(*current.current_plan, *revised),
                    pending_actions=(*revised, *remaining),
                )
                continue

            if self._success_criteria_met(goal, current, pending_patch):
                current = self._with_state(
                    current,
                    status=AgentRuntimeStatus.VALIDATING.value,
                    confidence=max(current.confidence, 0.75),
                )
                current = self._with_state(current, status=AgentRuntimeStatus.COMPLETED.value)
                break
            current = self._with_state(current, status=AgentRuntimeStatus.ACTING.value)

        if current.status not in {
            AgentRuntimeStatus.COMPLETED.value,
            AgentRuntimeStatus.BLOCKED.value,
            AgentRuntimeStatus.FAILED.value,
            AgentRuntimeStatus.AWAITING_CONFIRMATION.value,
        }:
            current = self._with_state(
                current,
                status=AgentRuntimeStatus.BLOCKED.value,
                blocked_reason="max_iterations_reached",
            )

        gathered_context = self._gathered_context(tuple(results))
        self._record_trace(context, goal, current, tuple(results), pending_patch)
        return AgentLoopResult(
            goal=goal,
            final_state=current,
            action_results=tuple(results),
            gathered_context=gathered_context,
            pending_patch=pending_patch,
            status=current.status,
        )

    @staticmethod
    def _with_state(
        state: AgentRuntimeState,
        *,
        status: str | None = None,
        current_plan: tuple[AgentAction, ...] | None = None,
        completed_actions: tuple[AgentAction, ...] | None = None,
        pending_actions: tuple[AgentAction, ...] | None = None,
        observations: tuple[ActionResult, ...] | None = None,
        blocked_reason: str | None = None,
        confidence: float | None = None,
        loop_iteration: int | None = None,
    ) -> AgentRuntimeState:
        return AgentRuntimeState(
            goal=state.goal,
            current_plan=state.current_plan if current_plan is None else current_plan,
            completed_actions=state.completed_actions if completed_actions is None else completed_actions,
            pending_actions=state.pending_actions if pending_actions is None else pending_actions,
            observations=state.observations if observations is None else observations,
            blocked_reason=state.blocked_reason if blocked_reason is None else blocked_reason,
            confidence=state.confidence if confidence is None else confidence,
            loop_iteration=state.loop_iteration if loop_iteration is None else loop_iteration,
            status=state.status if status is None else status,
        )

    @staticmethod
    def _next_confidence(current: float, result: ActionResult) -> float:
        if result.status == "success":
            return min(1.0, current + 0.08)
        if result.status == "skipped":
            return max(0.0, current - 0.03)
        return max(0.0, current - 0.18)

    @staticmethod
    def _success_criteria_met(
        goal: AgentGoal,
        state: AgentRuntimeState,
        pending_patch: PendingPatch | None,
    ) -> bool:
        successful_actions = {
            observation.action_name for observation in state.observations if observation.status == "success"
        }
        completed = {action.name for action in state.completed_actions}
        if "stop" in completed:
            return True
        if goal.kind in {"debug_fix", "fix_request", "stack_trace_o_error", "code_edit"}:
            return bool(pending_patch) and (
                "validate_patch" in successful_actions or "run_relevant_tests" in successful_actions
            )
        if goal.kind == "generate_module":
            return bool(pending_patch) and (
                "validate_generated_code" in successful_actions or "validate_patch" in successful_actions
            )
        if goal.kind in {"review", "revision"}:
            return {"analyze_risks", "suggest_tests"}.issubset(successful_actions)
        return "evaluate_progress" in successful_actions

    @staticmethod
    def _patch_from_result(result: ActionResult) -> PendingPatch | None:
        raw_patch = result.artifacts.get("pending_patch")
        return PendingPatch.from_dict(raw_patch if isinstance(raw_patch, dict) else None)

    def _patch_from_results(self, results: list[ActionResult]) -> PendingPatch | None:
        for result in reversed(results):
            parsed = self._patch_from_result(result)
            if parsed:
                return parsed
        return None

    @staticmethod
    def _fingerprint(state: AgentRuntimeState) -> tuple[object, ...]:
        return (
            tuple(action.name for action in state.completed_actions),
            tuple(action.name for action in state.pending_actions),
            tuple((item.action_name, item.status, item.output[:120], item.error[:120]) for item in state.observations),
        )

    @staticmethod
    def _gathered_context(results: tuple[ActionResult, ...]) -> str:
        pieces = []
        for result in results:
            if result.output:
                pieces.append(
                    f"[{result.action_name}:{result.status}]\n{_safe_trace_text(result.output, TRACE_OUTPUT_LIMIT)}"
                )
        return "\n\n".join(pieces)

    def _record_trace(
        self,
        context: AgentExecutionContext,
        goal: AgentGoal,
        state: AgentRuntimeState,
        results: tuple[ActionResult, ...],
        pending_patch: PendingPatch | None,
    ) -> None:
        store = context.workflow_store
        if store is None or not hasattr(store, "append"):
            return
        store.append(
            {
                "agent_goal": goal.to_dict(),
                "agent_plan": [action.to_dict() for action in state.current_plan],
                "agent_actions": [action.name for action in state.completed_actions],
                "agent_observations": [
                    {
                        "action_name": result.action_name,
                        "status": result.status,
                        "output": _safe_trace_text(result.output, TRACE_OUTPUT_LIMIT),
                        "error": _safe_trace_text(result.error, 300),
                    }
                    for result in results
                ],
                "agent_final_status": state.status,
                "agent_confidence": state.confidence,
                "agent_blocked_reason": state.blocked_reason,
                "agent_pending_patch_paths": list(pending_patch.paths) if pending_patch else [],
            }
        )


def _safe_trace_text(text: str, max_chars: int) -> str:
    return redact_sensitive_text(text, max_chars)
