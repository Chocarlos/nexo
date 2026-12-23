"""Contratos JSON ``nexo.sessions/1``, confirmaciones, leases y ciclo de vida sobre BridgeMultiplexer."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import nexo.cli as cli
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_lease import ConversationLease
from nexo.conversation_scope import ConversationScopeStore
from tests.terminal_bridge_harness import EngineProbe


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    captured = capsys.readouterr()
    return int(raised.value.code or 0), captured.out, captured.err


def _assert_session_envelope(payload: dict[str, Any], *, command: str, ok: bool, exit_code: int) -> None:
    assert payload["schema"] == "nexo.sessions/1"
    assert payload["command"] == command
    assert payload["ok"] is ok
    assert payload["status"] == ("ok" if ok else "error")
    assert payload["exit_code"] == exit_code
    assert isinstance(payload["reason"], str)
    assert isinstance(payload["error"], str)


# ───────────────────────── ayuda y flags retirados ─────────────────────────


def test_sessions_help_y_en_cli_general(capsys: pytest.CaptureFixture[str]) -> None:
    assert "sessions" in cli._CLI_COMMANDS
    code, out, err = _run_cli(["sessions", "--help"], capsys)
    assert code == 0 and err == ""
    for fragment in ("list", "show", "new", "rename", "archive", "restore", "delete", "--yes", "--json", "Codigos"):
        assert fragment in out

    code_root, out_root, _ = _run_cli(["--help"], capsys)
    assert code_root == 0 and "sessions" in out_root


@pytest.mark.parametrize("retired_flag", ["--session", "--session-id", "--force", "-f"])
def test_sessions_flags_retirados_indican_reemplazo(capsys: pytest.CaptureFixture[str], retired_flag: str) -> None:
    code, out, err = _run_cli(["sessions", "delete", "conv-1", retired_flag, "--json"], capsys)
    assert code == 2
    assert out == ""
    payload = json.loads(err)
    _assert_session_envelope(payload, command="usage", ok=False, exit_code=2)
    assert payload["reason"] == "retired_flag"
    assert "retirado" in payload["error"].lower()


@pytest.mark.parametrize(
    ("argv", "expected_command"),
    [
        (["sessions", "--desconocido"], "usage"),
        (["sessions", "desconocido"], "usage"),
        (["sessions", "show"], "show"),
        (["sessions", "rename", "conv-1"], "rename"),
        (["sessions", "show", "../escape"], "show"),
    ],
)
def test_sessions_errores_de_uso_van_a_stderr_en_ambos_formatos(
    capsys: pytest.CaptureFixture[str], argv: list[str], expected_command: str
) -> None:
    code_txt, out_txt, err_txt = _run_cli(argv, capsys)
    assert code_txt == 2 and out_txt == "" and err_txt.strip()

    code_json, out_json, err_json = _run_cli([*argv, "--json"], capsys)
    assert code_json == 2 and out_json == ""
    payload = json.loads(err_json)
    _assert_session_envelope(payload, command=expected_command, ok=False, exit_code=2)
    assert payload["reason"] == "usage" and payload["error"]


# ───────────────────────── CRUD + show con BridgeMultiplexer + ScriptedProvider ─────────────────────────


def test_sessions_list_vacio_no_crea_conversaciones_fantasma(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_root = tmp_path / "datos"
    code, out, err = _run_cli(["sessions", "list", "--data-root", str(data_root), "--json"], capsys)
    assert code == 0 and err == ""
    payload = json.loads(out)
    _assert_session_envelope(payload, command="list", ok=True, exit_code=0)
    assert payload["conversations"] == []
    assert payload["count"] == 0
    assert ConversationCatalog(ConversationScopeStore(data_root)).list(include_archived=True) == ()


def test_sessions_crud_completo_y_show_con_proveedor_guionizado(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe", response_text="respuesta desde sesion CLI") as probe:
        data_root = probe.data_root

        # new
        code, out, err = _run_cli(
            ["sessions", "new", "--title", "Revision CLI", "--data-root", str(data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        created_payload = json.loads(out)
        _assert_session_envelope(created_payload, command="new", ok=True, exit_code=0)
        conv_id = created_payload["conversation"]["conversation_id"]
        assert created_payload["conversation"]["title"] == "Revision CLI"

        # Ejecuta un turno real por exec --conversation para poblar historial via BridgeMultiplexer + ScriptedProvider
        turn_code, turn_out, _ = _run_cli(
            ["exec", "--conversation", conv_id, "--data-root", str(data_root), "--json", "hola sesion"], capsys
        )
        assert turn_code == 0
        assert json.loads(turn_out)["response"] == "respuesta desde sesion CLI"

        # show
        code, out, err = _run_cli(["sessions", "show", conv_id, "--data-root", str(data_root), "--json"], capsys)
        assert code == 0 and err == ""
        shown = json.loads(out)
        _assert_session_envelope(shown, command="show", ok=True, exit_code=0)
        assert shown["conversation"]["conversation_id"] == conv_id
        assert shown["conversation"]["hosted_elsewhere"] is False
        assert shown["scope"]["conversation_id"] == conv_id
        assert any(msg["content"] == "respuesta desde sesion CLI" for msg in shown["history"]["messages"])

        # list (texto legible por defecto + json)
        code_txt, out_txt, err_txt = _run_cli(["sessions", "list", "--data-root", str(data_root)], capsys)
        assert code_txt == 0 and err_txt == "" and conv_id in out_txt and "Revision CLI" in out_txt

        # rename
        code, out, err = _run_cli(
            ["sessions", "rename", conv_id, "Titulo Nuevo", "--data-root", str(data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        renamed = json.loads(out)
        _assert_session_envelope(renamed, command="rename", ok=True, exit_code=0)
        assert renamed["conversation"]["title"] == "Titulo Nuevo"

        # archive
        code, out, err = _run_cli(["sessions", "archive", conv_id, "--data-root", str(data_root), "--json"], capsys)
        assert code == 0 and err == ""
        archived = json.loads(out)
        _assert_session_envelope(archived, command="archive", ok=True, exit_code=0)
        assert archived["conversation"]["archived_at"] is not None

        # list --archived
        code, out, _ = _run_cli(["sessions", "list", "--archived", "--data-root", str(data_root), "--json"], capsys)
        assert code == 0
        assert [row["conversation_id"] for row in json.loads(out)["conversations"]] == [conv_id]

        # restore
        code, out, err = _run_cli(["sessions", "restore", conv_id, "--data-root", str(data_root), "--json"], capsys)
        assert code == 0 and err == ""
        restored = json.loads(out)
        _assert_session_envelope(restored, command="restore", ok=True, exit_code=0)
        assert restored["conversation"]["archived_at"] is None


# ───────────────────────── delete con confirmacion ─────────────────────────


def test_sessions_delete_sin_tty_exige_bandera_explicita(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    summary = catalog.create("conv-del", title="Para borrar")

    with patch("sys.stdin.isatty", return_value=False):
        code, out, err = _run_cli(
            ["sessions", "delete", summary.conversation_id, "--data-root", str(data_root), "--json"], capsys
        )
    assert code == 2 and out == ""
    payload = json.loads(err)
    _assert_session_envelope(payload, command="delete", ok=False, exit_code=2)
    assert payload["reason"] == "confirmation_required"
    assert "--yes" in payload["error"]
    assert catalog.get(summary.conversation_id).conversation_id == summary.conversation_id

    # --confirm incorrecto falla cerrado
    code_bad, out_bad, err_bad = _run_cli(
        [
            "sessions",
            "delete",
            summary.conversation_id,
            "--confirm",
            "borrar otra",
            "--data-root",
            str(data_root),
            "--json",
        ],
        capsys,
    )
    assert code_bad == 2 and out_bad == ""
    assert json.loads(err_bad)["reason"] == "confirmation_required"
    assert catalog.get(summary.conversation_id).conversation_id == summary.conversation_id

    # --yes elimina mediante BridgeMultiplexer
    code_ok, out_ok, err_ok = _run_cli(
        ["sessions", "delete", summary.conversation_id, "--yes", "--data-root", str(data_root), "--json"], capsys
    )
    assert code_ok == 0 and err_ok == ""
    deleted = json.loads(out_ok)
    _assert_session_envelope(deleted, command="delete", ok=True, exit_code=0)
    assert deleted["deleted"] is True and deleted["conversation_id"] == summary.conversation_id
    assert all(item.conversation_id != summary.conversation_id for item in catalog.list(include_archived=True))


def test_sessions_delete_con_tty_pide_confirmacion_escrita(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    summary = catalog.create("conv-tty", title="Interactiva")

    monkeypatch.setattr("sys.stdin", io.StringIO("equivocado\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    code_abort, out_abort, err_abort = _run_cli(
        ["sessions", "delete", summary.conversation_id, "--data-root", str(data_root), "--json"], capsys
    )
    assert code_abort == 1 and out_abort == ""
    assert json.loads(err_abort)["reason"] == "cancelled"
    assert catalog.get(summary.conversation_id).conversation_id == summary.conversation_id

    monkeypatch.setattr("sys.stdin", io.StringIO(f"borrar {summary.conversation_id}\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    code_ok, out_ok, err_ok = _run_cli(
        ["sessions", "delete", summary.conversation_id, "--data-root", str(data_root), "--json"], capsys
    )
    assert code_ok == 0 and err_ok == ""
    assert json.loads(out_ok)["deleted"] is True


# ───────────────────────── proteccion de lease ─────────────────────────


def test_sessions_respeta_lease_ajeno_e_informa_sin_robar(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    summary = catalog.create("conv-leased", title="Hospedada")
    lease = ConversationLease.acquire(data_root, summary.conversation_id)
    try:
        # list informa hosted_elsewhere=True
        code_list, out_list, err_list = _run_cli(["sessions", "list", "--data-root", str(data_root), "--json"], capsys)
        assert code_list == 0 and err_list == ""
        rows = json.loads(out_list)["conversations"]
        assert len(rows) == 1 and rows[0]["hosted_elsewhere"] is True

        # show / rename / archive / delete fallan con codigo 4 sin robar el lease
        for sub_argv in (
            ["show", summary.conversation_id],
            ["rename", summary.conversation_id, "Otro"],
            ["archive", summary.conversation_id],
            ["delete", summary.conversation_id, "--yes"],
        ):
            code, out, err = _run_cli(["sessions", *sub_argv, "--data-root", str(data_root), "--json"], capsys)
            assert code == 4 and out == ""
            payload = json.loads(err)
            _assert_session_envelope(payload, command=sub_argv[0], ok=False, exit_code=4)
            assert payload["reason"] == "lease_busy"
            assert payload["hosted_elsewhere"] is True

        assert catalog.get(summary.conversation_id).title == "Hospedada"
    finally:
        lease.close()


def test_sessions_delete_tty_texto_legible_envia_prompt_a_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    summary = catalog.create("conv-texto", title="Interactiva legible")

    monkeypatch.setattr("sys.stdin", io.StringIO(f"borrar {summary.conversation_id}\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    code, out, err = _run_cli(["sessions", "delete", summary.conversation_id, "--data-root", str(data_root)], capsys)
    assert code == 0
    assert "ATENCION:" in err and f"borrar {summary.conversation_id}" in err
    assert f"borrar {summary.conversation_id}" not in out
    assert f"Conversacion eliminada: {summary.conversation_id}" in out
