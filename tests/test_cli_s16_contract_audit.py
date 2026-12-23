"""Auditoria S16 integral de contratos CLI (`nexo ui`, `sessions`, `approvals`, `missions`, `exec`)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

import nexo.cli as cli
from nexo.cli_sessions import SCHEMA as SESSIONS_SCHEMA
from nexo.cli_sessions import emit_cli_error
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_lease import ConversationLease
from nexo.conversation_scope import ConversationScopeStore
from tests.terminal_bridge_harness import EngineProbe
from tests.test_cli_approvals import _create_pending_job_via_exec, _edit_script
from tests.test_cli_missions import _seed_mission


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    captured = capsys.readouterr()
    return int(raised.value.code or 0), captured.out, captured.err


def _assert_v1_envelope(payload: dict[str, Any], *, schema: str, command: str, ok: bool, exit_code: int) -> None:
    assert payload["schema"] == schema
    assert payload["command"] == command
    assert payload["ok"] is ok
    assert payload["status"] == ("ok" if ok else "error")
    assert payload["exit_code"] == exit_code
    assert isinstance(payload["reason"], str)
    assert isinstance(payload["error"], str)


def test_s16_ui_cli_flags_y_fail_closed_sin_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Ayuda disponible sin requerir TTY.
    code_h, out_h, err_h = _run_cli(["ui", "--help"], capsys)
    assert code_h == 0 and err_h == "" and "--conversation" in out_h

    # Flags mutuamente excluyentes y IDs invalidos rechazan con exit 2.
    for bad in (
        ["ui", "--continue", "--new"],
        ["ui", "--demo", "--conversation", "conv-1"],
        ["ui", "--conversation", "a", "--conversation", "b"],
        ["ui", "--conversation", "bad/id"],
        ["ui", "--token", "secret"],
    ):
        code, out, err = _run_cli(bad, capsys)
        assert code == 2 and (out or err)

    # Sin conversaciones previas, --continue falla cerrado con exit 2.
    empty_data = tmp_path / "empty_nexo"
    monkeypatch.setenv("NEXO_DATA_DIR", str(empty_data))
    code_c, _, _ = _run_cli(["ui", "--continue"], capsys)
    assert code_c == 2

    # Crear conversacion real; sin TTY real todos los modos de entrada devuelven 2 sin construir engine.
    catalog = ConversationCatalog(ConversationScopeStore(empty_data))
    created = catalog.create("conv-ui-audit", title="Audit UI")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    for ok_args in (
        ["ui"],
        ["ui", "--demo"],
        ["ui", "--new"],
        ["ui", "--continue"],
        ["ui", "--conversation", created.conversation_id],
    ):
        code, _, err = _run_cli(ok_args, capsys)
        assert code == 2 and "nexo exec" in err


def test_s16_flujo_integrado_sessions_exec_approvals_missions_y_leases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1) sessions: crear, renombrar, mostrar, archivar, restaurar, borrado fail-closed sin TTY.
    data_root = tmp_path / "datos_sessions"
    code_new, out_new, _ = _run_cli(
        ["sessions", "new", "--title", "Auditoria S16", "--data-root", str(data_root), "--json"], capsys
    )
    assert code_new == 0
    new_payload = json.loads(out_new)
    _assert_v1_envelope(new_payload, schema="nexo.sessions/1", command="new", ok=True, exit_code=0)
    cid = new_payload["conversation"]["conversation_id"]

    code_ren, out_ren, _ = _run_cli(
        ["sessions", "rename", cid, "Auditoria Renombrada", "--data-root", str(data_root), "--json"], capsys
    )
    assert code_ren == 0 and json.loads(out_ren)["conversation"]["title"] == "Auditoria Renombrada"

    code_arch, out_arch, _ = _run_cli(["sessions", "archive", cid, "--data-root", str(data_root), "--json"], capsys)
    assert code_arch == 0 and json.loads(out_arch)["conversation"]["archived_at"] is not None

    code_rest, out_rest, _ = _run_cli(["sessions", "restore", cid, "--data-root", str(data_root), "--json"], capsys)
    assert code_rest == 0 and json.loads(out_rest)["conversation"]["archived_at"] is None

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    code_del_no_tty, _, err_del = _run_cli(["sessions", "delete", cid, "--data-root", str(data_root), "--json"], capsys)
    assert code_del_no_tty == 2
    _assert_v1_envelope(json.loads(err_del), schema="nexo.sessions/1", command="delete", ok=False, exit_code=2)

    # Lease ocupado en sessions/approvals/missions devuelve EXIT_LEASE_BUSY == 4; exec devuelve 3 con reason="lease_busy".
    with EngineProbe(tmp_path / "probe_appr", scripts=_edit_script(), response_text="OK") as probe:
        pending_cid = _create_pending_job_via_exec(probe)
        capsys.readouterr()  # Limpiar progreso stderr del exec semilla.
        lease = ConversationLease.acquire(probe.data_root, pending_cid)
        try:
            code_sl, _, err_sl = _run_cli(
                ["sessions", "show", pending_cid, "--data-root", str(probe.data_root), "--json"], capsys
            )
            assert code_sl == 4
            p_sl = json.loads(err_sl)
            _assert_v1_envelope(p_sl, schema="nexo.sessions/1", command="show", ok=False, exit_code=4)
            assert p_sl["reason"] == "lease_busy"

            code_al, _, err_al = _run_cli(
                ["approvals", "list", "--conversation", pending_cid, "--data-root", str(probe.data_root), "--json"],
                capsys,
            )
            assert code_al == 4 and json.loads(err_al)["reason"] == "lease_busy"

            code_el, out_el, _ = _run_cli(
                ["exec", "--conversation", pending_cid, "--data-root", str(probe.data_root), "--json", "hola"], capsys
            )
            assert code_el == 3 and json.loads(out_el)["reason"] == "lease_busy"
        finally:
            lease.close()

        # Sin lease ocupado, approvals list y approve con --token-stdin funcionan con envelope v1.
        code_ls, out_ls, _ = _run_cli(
            ["approvals", "list", "--conversation", pending_cid, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_ls == 0
        ls_payload = json.loads(out_ls)
        _assert_v1_envelope(ls_payload, schema="nexo.approvals/1", command="list", ok=True, exit_code=0)
        assert ls_payload["items"]

        # Sin TTY ni --token-stdin: fail closed (exit 2).
        aid = ls_payload["items"][0]["id"]
        code_fail, _, err_fail = _run_cli(
            ["approvals", "approve", aid, "--conversation", pending_cid, "--data-root", str(probe.data_root), "--json"],
            capsys,
        )
        assert code_fail == 2 and json.loads(err_fail)["reason"] == "token_required"

        # Rechazar por --token-stdin o pasar secreto por argv rechazado.
        code_tok, _, err_tok = _run_cli(
            ["approvals", "approve", aid, "--token=secret", "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_tok == 2 and json.loads(err_tok)["reason"] == "argv_token_forbidden"

        monkeypatch.setattr("sys.stdin", io.StringIO("aprobar\n"))
        code_ok, out_ok, _ = _run_cli(
            [
                "approvals",
                "approve",
                aid,
                "--conversation",
                pending_cid,
                "--token-stdin",
                "--data-root",
                str(probe.data_root),
                "--json",
            ],
            capsys,
        )
        assert code_ok == 0
        _assert_v1_envelope(json.loads(out_ok), schema="nexo.approvals/1", command="approve", ok=True, exit_code=0)

    # Missions: list, show, cancel sin TTY -> exit 2, cancel --yes -> ok, lease -> exit 4.
    with EngineProbe(tmp_path / "probe_miss", response_text="OK") as mprobe:
        mid, _ = _seed_mission(mprobe, "conv-m-audit", status="blocked")
        code_ml, out_ml, _ = _run_cli(["missions", "list", "--data-root", str(mprobe.data_root), "--json"], capsys)
        assert code_ml == 0
        _assert_v1_envelope(json.loads(out_ml), schema="nexo.missions/1", command="list", ok=True, exit_code=0)

        code_ms, out_ms, _ = _run_cli(["missions", "show", mid, "--data-root", str(mprobe.data_root), "--json"], capsys)
        assert code_ms == 0
        _assert_v1_envelope(json.loads(out_ms), schema="nexo.missions/1", command="show", ok=True, exit_code=0)

        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        code_mc_fail, _, err_mc = _run_cli(
            ["missions", "cancel", mid, "--data-root", str(mprobe.data_root), "--json"], capsys
        )
        assert code_mc_fail == 2 and json.loads(err_mc)["reason"] == "confirmation_required"

        lease_m = ConversationLease.acquire(mprobe.data_root, "conv-m-audit")
        try:
            code_mle, _, err_mle = _run_cli(
                ["missions", "show", mid, "--data-root", str(mprobe.data_root), "--json"], capsys
            )
            assert code_mle == 4 and json.loads(err_mle)["reason"] == "lease_busy"
        finally:
            lease_m.close()

        code_mc_ok, out_mc_ok, _ = _run_cli(
            ["missions", "cancel", mid, "--yes", "--data-root", str(mprobe.data_root), "--json"], capsys
        )
        assert code_mc_ok == 0
        _assert_v1_envelope(json.loads(out_mc_ok), schema="nexo.missions/1", command="cancel", ok=True, exit_code=0)


def test_emit_cli_error_redacta_secretos_en_stderr_json(capsys: pytest.CaptureFixture[str]) -> None:
    secret = "sk-proj-secret1234567890abcdef"
    code = emit_cli_error(
        SESSIONS_SCHEMA,
        "show",
        f"Fallo tecnico con llave {secret}",
        as_json=True,
        exit_code=1,
        reason="bridge_error",
    )
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert secret not in captured.err
    payload = json.loads(captured.err)
    assert secret not in payload["error"]
