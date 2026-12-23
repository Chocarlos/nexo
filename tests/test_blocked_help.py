"""Ayuda de usuario para bloqueos de accion: solo presentacion, el runtime no cambia."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from nexo.blocked_help import blocked_help_text
from nexo.commands.status_rendering import render_runtime_operator_panel


def _snapshot(**overrides):
    base = {
        "active_job_id": "job-123456789abc",
        "active_status": "blocked",
        "active_mode": "BUILD",
        "progress_percent": 40,
        "active_objective": "",
        "active_plan": (),
        "mission_todos": (),
        "next_action": "",
        "last_event": "",
        "files_read": (),
        "files_modified": (),
        "tests_run": (),
        "validation_status": "",
        "risk_summary": "",
        "pending_approvals_count": 0,
        "artifacts_path": "",
        "blocked_reason": "",
    }
    return SimpleNamespace(**{**base, **overrides})


@pytest.mark.parametrize(
    "reason,fragment",
    [
        ("action_intent_not_persisted", "intencion"),
        ("action_effect_ambiguous: write_file a1", "no se sabe si"),
    ],
)
def test_help_text_es_names_the_cause_and_recommends_resume(reason: str, fragment: str) -> None:
    text = blocked_help_text(reason)
    assert fragment in text.lower() and "POST /missions/<id>/resume" in text


@pytest.mark.parametrize("language", ["es", "en"])
@pytest.mark.parametrize("reason", ["action_intent_not_persisted", "action_effect_ambiguous"])
def test_help_never_recommends_a_slash_command_that_does_not_exist(reason: str, language: str) -> None:
    # /resume no es un comando de chat (ni CLI ni Desktop): la unica via de reanudar es la API local.
    from nexo.command_catalog import public_command_names

    text = blocked_help_text(reason, language=language)
    assert not re.search(r"(?<!\S)/resume\b", text)
    for command in re.findall(r"(?<!\S)/[a-z][a-z-]*(?![\w/<-])", text):
        assert command in public_command_names(), command


def test_help_text_en_and_unknown_reasons() -> None:
    assert "unclear whether" in blocked_help_text("action_effect_ambiguous: write_file a1", language="en")
    assert "POST /missions/<id>/resume" in blocked_help_text("action_intent_not_persisted", language="en")
    assert blocked_help_text("otro_motivo") == ""
    assert blocked_help_text("") == ""
    assert blocked_help_text("action_intent_not_persisted", language="fr") == blocked_help_text(
        "action_intent_not_persisted"
    )


def test_cli_operator_panel_shows_the_blocked_reason_with_help() -> None:
    lines = render_runtime_operator_panel(_snapshot(blocked_reason="action_effect_ambiguous: write_file a1"))
    joined = "\n".join(lines)
    assert "action_effect_ambiguous: write_file a1" in joined
    assert "POST /missions/<id>/resume" in joined


def test_cli_operator_panel_without_blocked_reason_is_unchanged() -> None:
    assert not any("Bloqueo" in line for line in render_runtime_operator_panel(_snapshot()))
    lines = render_runtime_operator_panel(_snapshot(blocked_reason="otro_motivo"))
    assert any("otro_motivo" in line for line in lines)
    assert not any("/resume" in line for line in lines)
