"""Persistent response focus, independent of mission and permission modes."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from nexo.modes import DEFAULT_MODE, MODE_PROMPTS
from nexo.storage import _jsonl_lock_for

if TYPE_CHECKING:
    from nexo.session import SessionManager

TURN_MODES = tuple(MODE_PROMPTS)
TURN_MODE_CONTROLS = ("auto", "pinned")


def mode_snapshot(session: SessionManager) -> dict[str, object]:
    return {
        "control": "pinned" if session.mode_is_pinned else "auto",
        "pinned_mode": session.mode if session.mode_is_pinned else None,
        "effective_mode": session.last_effective_mode if session.last_effective_mode in TURN_MODES else None,
    }


def validate_mode_change(control: object, mode: object = None) -> tuple[str, str]:
    if not isinstance(control, str) or control not in TURN_MODE_CONTROLS:
        raise ValueError("mode.set.control debe ser auto o pinned")
    if control == "auto":
        if mode is not None and (not isinstance(mode, str) or mode not in TURN_MODES):
            raise ValueError("mode.set.mode debe ser un enfoque valido")
        return control, DEFAULT_MODE
    if not isinstance(mode, str) or mode not in TURN_MODES:
        raise ValueError("mode.set.mode debe ser un enfoque valido")
    return control, mode


def set_response_mode(session: SessionManager, control: object, mode: object = None) -> dict[str, object]:
    selected_control, selected_mode = validate_mode_change(control, mode)
    pinned = selected_control == "pinned"
    store = session.state_store
    # Re-read under the same per-file lock as SessionManager.save(): changing a
    # setting must not overwrite newer history with this engine's old snapshot.
    with _jsonl_lock_for(store.state_file):
        latest = store.load(DEFAULT_MODE)
        updated = replace(latest, mode=selected_mode, mode_is_pinned=pinned)
        try:
            store.save(updated)
        except Exception:
            # A failure after atomic replacement can still have committed the
            # setting. Report the observed state instead of rolling memory back.
            if not store.state_file.is_file():
                raise
            committed = store.load(DEFAULT_MODE)
            if (committed.mode, committed.mode_is_pinned) != (selected_mode, pinned):
                raise
        session.mode = selected_mode
        session.mode_is_pinned = pinned
    return mode_snapshot(session)
