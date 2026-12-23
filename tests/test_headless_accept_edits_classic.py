"""Classic edits remain pending in exec and resume in the same conversation."""

from __future__ import annotations

from pathlib import Path

import pytest

from nexo.conversation_scope import ConversationScopeStore
from nexo.headless_turn import EXIT_NEEDS_APPROVAL
from tests.test_headless_turn import EDIT_OBJECTIVE, _Harness, _project, _run


@pytest.mark.parametrize("decision", ["/approve", "/deny"])
def test_classic_accept_edits_reopens_with_a_pending_patch(
    tmp_path: Path, decision: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    root = _project(tmp_path)
    before = (root / "calc.py").read_bytes()
    response = "Actualizo la función.\n\n```python path=calc.py\ndef add(a, b):\n    return a + b\n```"
    harness = _Harness(text=response)
    result = _run(tmp_path, root, EDIT_OBJECTIVE, harness, permission="accept_edits", mode="programacion")
    assert result.exit_code == EXIT_NEEDS_APPROVAL, result.to_dict()
    assert result.pending is not None and result.pending["kind"] == "patch"
    assert (root / "calc.py").read_bytes() == before

    scopes = ConversationScopeStore(tmp_path / "datos")
    resumed = harness(scopes.load(result.conversation_id), scopes)
    try:
        assert resumed.pending_patch is not None
        response = resumed.process(decision)
        assert resumed.pending_patch is None, response
        if decision == "/approve":
            assert "return a + b" in (root / "calc.py").read_text(encoding="utf-8")
            assert resumed.patcher.last_record is not None
            assert resumed.patcher.last_record.applied_by == "classic"
        else:
            assert (root / "calc.py").read_bytes() == before
    finally:
        resumed.close()
