from __future__ import annotations

from nexo.contracts import ReasoningEffort


def configured_reasoning_effort(turn) -> ReasoningEffort | None:
    manual_effort = ReasoningEffort.from_value(turn.reasoning_effort_override)
    if manual_effort is not None:
        return manual_effort
    if turn.operational_memory:
        manual_effort = ReasoningEffort.from_value(turn.operational_memory.snapshot().preferences.preferred_effort)
        if manual_effort is not None:
            return manual_effort
    if getattr(turn, "user_config_manager", None):
        return ReasoningEffort.from_value(turn.user_config_manager.snapshot().preferences.default_reasoning_effort)
    return None


def required_tools_for_expected_actions(expected_actions: tuple[str, ...]) -> tuple[str, ...]:
    if not expected_actions:
        return ()
    from nexo.action_contracts import tool_for_action_kind

    tools: list[str] = []
    for action in expected_actions:
        try:
            tool = tool_for_action_kind(action)
        except ValueError:
            tool = str(action)
        if tool and tool not in tools:
            tools.append(tool)
    return tuple(tools)


def job_priority_for_route(route) -> int:
    effort = getattr(route.reasoning_effort, "value", "")
    if effort == "xhigh":
        return 3
    if effort == "high":
        return 2
    if route.deep_analysis:
        return 1
    return 0
