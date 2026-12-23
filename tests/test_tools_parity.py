from __future__ import annotations

from collections.abc import Callable

from nexo.action_contracts import ACTION_KIND_TOOL_MAP
from nexo.tools import ACTION_REGISTRY, AgentToolRegistry, ToolResult, ToolSpec


def _build_specs_without_init() -> dict[str, ToolSpec]:
    registry = AgentToolRegistry.__new__(AgentToolRegistry)
    return AgentToolRegistry._build_specs(registry)


def _handler_name(handler: Callable[..., ToolResult]) -> str:
    return getattr(handler, "__name__", "")


def test_action_registry_and_tool_specs_cover_canonical_action_tools() -> None:
    registry_actions = {kind.value for kind in ACTION_REGISTRY}
    spec_actions = set(_build_specs_without_init())
    canonical_tool_actions = set(ACTION_KIND_TOOL_MAP.values())

    assert registry_actions == canonical_tool_actions
    assert registry_actions <= spec_actions


def test_action_registry_and_tool_specs_point_to_same_handlers() -> None:
    specs = _build_specs_without_init()
    registry_handlers = {kind.value: _handler_name(handler) for kind, handler in ACTION_REGISTRY.items()}
    spec_handlers = {
        name: _handler_name(getattr(spec.handler, "__func__", spec.handler))
        for name, spec in specs.items()
        if name in registry_handlers
    }

    assert registry_handlers == spec_handlers
