"""Regression tests for hardening fixes in chatbot/risk_policy.py.

effective_decision() must NOT let a one-shot user "approved"/"si" downgrade a
confirm_strict gate to auto_approve. confirm_strict is satisfiable only via the
exact-token path; a yes/approved keyword must keep it strict. A plain (non-strict)
confirm may still be downgraded by an explicit yes.

Each test fails against the pre-fix code and passes after the fix.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from nexo.risk_policy import ProjectRiskPolicy, RiskClass


def _policy() -> ProjectRiskPolicy:
    return ProjectRiskPolicy.load(Path(tempfile.mkdtemp()))


def test_user_yes_does_not_downgrade_confirm_strict() -> None:
    policy = _policy()
    # FILE_DELETE defaults to confirm_strict.
    base = policy.decision_for_class(RiskClass.FILE_DELETE)
    assert base.confirmation_policy == "confirm_strict"

    for keyword in ("approved", "approve", "yes", "si"):
        decision = policy.effective_decision(
            RiskClass.FILE_DELETE,
            user_decision=keyword,
        )
        # Must stay strict; a casual yes/si can never collapse the strict gate.
        assert decision.confirmation_policy == "confirm_strict", (
            f"keyword={keyword!r} wrongly downgraded confirm_strict to {decision.confirmation_policy}"
        )
        # And it still requires confirmation (not auto_approve).
        assert decision.requires_confirmation is True


def test_sensitive_path_strict_not_downgraded_by_yes() -> None:
    policy = _policy()
    # A sensitive path forces confirm_strict even on a FILE_WRITE.
    decision = policy.effective_decision(
        RiskClass.FILE_WRITE,
        sensitive_path=".env",
        user_decision="si",
    )
    assert decision.confirmation_policy == "confirm_strict"


def test_user_yes_still_downgrades_plain_confirm() -> None:
    # The legitimate one-shot downgrade for non-strict confirm must still work.
    policy = _policy()
    base = policy.decision_for_class(RiskClass.FILE_WRITE)
    assert base.confirmation_policy == "confirm"

    decision = policy.effective_decision(
        RiskClass.FILE_WRITE,
        user_decision="si",
    )
    assert decision.confirmation_policy == "auto_approve"
    assert decision.requires_confirmation is False
