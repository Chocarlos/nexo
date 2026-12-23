"""Estados de salida CLI sin enviar decisiones ni borrar conversaciones."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from tests.test_cli_sessions import _assert_session_envelope, _run_cli


def test_sessions_delete_con_eof_conserva_la_conversacion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    session = catalog.create("conv-eof", title="Sesión conservada")
    stdin = io.StringIO()
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr("sys.stdin", stdin)

    code, out, err = _run_cli(
        ["sessions", "delete", session.conversation_id, "--data-root", str(data_root), "--json"], capsys
    )

    assert code == 1 and out == ""
    payload = json.loads(err)
    _assert_session_envelope(payload, command="delete", ok=False, exit_code=code)
    assert payload["reason"] == "cancelled"
    assert catalog.get(session.conversation_id).title == session.title


@pytest.mark.parametrize("command", ["approvals", "missions", "sessions"])
def test_json_de_listado_vacio_conserva_sobre_versionado(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    code, out, err = _run_cli([command, "--json", "list", "--data-root", str(tmp_path / "datos")], capsys)

    assert code == 0 and err == ""
    payload = json.loads(out)
    assert {key: payload[key] for key in ("schema", "command", "ok", "status", "exit_code", "reason", "error")} == {
        "schema": f"nexo.{command}/1",
        "command": "list",
        "ok": True,
        "status": "ok",
        "exit_code": 0,
        "reason": "",
        "error": "",
    }
