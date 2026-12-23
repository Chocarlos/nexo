from __future__ import annotations

import pytest

from nexo.turn_outcomes import TurnOutcomeState, outcome_from_validation
from nexo.validator import ValidationResult


def test_validation_classification_is_optional_for_existing_callers() -> None:
    legacy = ValidationResult("PASS", ("ok",), ())
    assert legacy.classification == ""
    assert ValidationResult("REVISE", classification="missing_evidence").classification == "missing_evidence"


@pytest.mark.parametrize(
    ("status", "classification", "task_status", "awaiting", "expected"),
    [
        ("PASS", "ok", "completed", False, "ok"),
        ("REVISE", "incomplete", "review_warning", False, "partial"),
        ("REVISE", "missing_evidence", "review_warning", False, "partial"),
        ("REVISE", "unverified_claim", "blocked", False, "validation_blocked"),
        ("FAIL", "unsafe", "blocked", False, "unsafe"),
        ("PASS", "ok", "awaiting_patch_confirmation", True, "needs_input"),
    ],
)
def test_validation_outcomes_are_semantically_distinct(
    status: str,
    classification: str,
    task_status: str,
    awaiting: bool,
    expected: str,
) -> None:
    state = outcome_from_validation(
        status=status,
        classification=classification,
        task_status=task_status,
        awaiting_input=awaiting,
        auto_model=True,
    )

    assert state.outcome == expected
    if expected == "partial":
        assert "use_more_capable_model" in state.recovery_actions


def test_outcome_contract_validates_actions_and_model_recovery_policy() -> None:
    assert TurnOutcomeState.ok().outcome == "ok"
    assert TurnOutcomeState.needs_input().recovery_actions == ("provide_input",)
    assert TurnOutcomeState.provider_unavailable().recovery_actions == ("retry", "configure_provider")
    assert TurnOutcomeState.unsafe().recovery_actions == ("view_diagnostic",)
    with pytest.raises(ValueError, match="Outcome"):
        TurnOutcomeState("unknown")
    with pytest.raises(ValueError, match="Accion"):
        TurnOutcomeState("ok", ("unknown",))
    assert outcome_from_validation(
        status="FAIL", classification="other", task_status="failed", awaiting_input=False, auto_model=False
    ).recovery_actions == ("retry", "view_diagnostic")
    assert outcome_from_validation(
        status="REVISE", classification="other", task_status="completed", awaiting_input=False, auto_model=False
    ).recovery_actions == ("retry",)
