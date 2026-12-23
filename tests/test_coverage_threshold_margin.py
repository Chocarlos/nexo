from __future__ import annotations

from types import SimpleNamespace

import pytest

import nexo.llm_providers as providers
from nexo.core_turn_config import (
    configured_reasoning_effort,
    job_priority_for_route,
    required_tools_for_expected_actions,
)


def test_reasoning_effort_falls_back_to_user_configuration() -> None:
    preferences = SimpleNamespace(default_reasoning_effort="high")
    turn = SimpleNamespace(
        reasoning_effort_override=None,
        operational_memory=None,
        user_config_manager=SimpleNamespace(snapshot=lambda: SimpleNamespace(preferences=preferences)),
    )

    assert configured_reasoning_effort(turn).value == "high"

    no_preferences = SimpleNamespace(
        reasoning_effort_override=None,
        operational_memory=None,
        user_config_manager=None,
    )
    assert configured_reasoning_effort(no_preferences) is None


def test_expected_actions_preserve_unknown_kinds_and_deduplicate() -> None:
    assert required_tools_for_expected_actions(()) == ()
    assert required_tools_for_expected_actions(("unknown-action", "unknown-action")) == ("unknown-action",)


@pytest.mark.parametrize(
    ("effort", "deep_analysis", "expected"),
    [("xhigh", False, 3), ("high", False, 2), ("medium", True, 1), ("medium", False, 0)],
)
def test_job_priority_covers_every_route_tier(effort: str, deep_analysis: bool, expected: int) -> None:
    route = SimpleNamespace(reasoning_effort=SimpleNamespace(value=effort), deep_analysis=deep_analysis)
    assert job_priority_for_route(route) == expected


def test_provider_package_lazy_exports_and_rejects_unknown_names() -> None:
    providers.__dict__.pop("provider_display_name", None)
    assert callable(providers.__getattr__("provider_display_name"))
    with pytest.raises(AttributeError, match="missing_provider"):
        providers.__getattr__("missing_provider")
