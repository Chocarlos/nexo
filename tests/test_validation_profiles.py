from __future__ import annotations

from nexo.validation_profiles import (
    ValidationProfile,
    ValidationTaskKind,
    extract_evidence_paths,
)


def _profile(**overrides):
    values = {
        "effective_mode": "chat",
        "route_reason": "general",
        "expects_patch": False,
        "expected_actions": (),
        "artifact_paths": (),
    }
    values.update(overrides)
    return ValidationProfile.derive(**values)


def test_profile_derives_review_fix_change_and_answer_contracts() -> None:
    review = _profile(effective_mode="revision", artifact_paths=(r"src\App.tsx", "src/App.tsx"))
    assert review.intent.task_kind is ValidationTaskKind.REVIEW
    assert review.languages == ("react-typescript",)
    assert review.requires_review_structure and review.requires_file_evidence

    fix = _profile(route_reason="stack_trace_o_error")
    assert fix.requires_patch
    assert _profile(expects_patch=True).intent.task_kind is ValidationTaskKind.CHANGE
    assert _profile().intent.task_kind is ValidationTaskKind.ANSWER


def test_profile_maps_actions_deduplicates_and_checks_coverage() -> None:
    profile = _profile(
        expected_actions=("run_tests", "audit_security", "run_tests", "unknown"),
        artifact_paths=("README.md", "unknown.xyz", "README.md"),
    )
    assert profile.intent.expected_actions == ("run_tests", "audit_security", "unknown")
    assert profile.languages == ("markdown", "unknown")
    assert profile.coverage_issues("tests de seguridad completos") == ()
    assert profile.coverage_issues("sin pruebas") == ("La respuesta no cubre: seguridad solicitada.",)


def test_extract_evidence_paths_deduplicates_line_anchors_and_ignores_nonpaths() -> None:
    assert extract_evidence_paths("src/app.py:12 src/app.py:40 README.md nope.exe") == ["src/app.py", "README.md"]
