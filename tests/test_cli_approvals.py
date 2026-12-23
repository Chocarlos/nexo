"""Contratos JSON ``nexo.approvals/1``, seguridad de token humano y BridgeMultiplexer real."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

import nexo.cli as cli
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_lease import ConversationLease
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.llm_providers.base import ToolCall
from nexo.mcp_approval_broker import McpApprovalBroker
from tests.terminal_bridge_harness import EngineProbe
from tests.test_headless_turn import DIFF, EDIT_OBJECTIVE


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    captured = capsys.readouterr()
    return int(raised.value.code or 0), captured.out, captured.err


def _assert_approval_envelope(payload: dict[str, Any], *, command: str, ok: bool, exit_code: int) -> None:
    assert payload["schema"] == "nexo.approvals/1"
    assert payload["command"] == command
    assert payload["ok"] is ok
    assert payload["status"] == ("ok" if ok else "error")
    assert payload["exit_code"] == exit_code
    assert isinstance(payload["reason"], str)
    assert isinstance(payload["error"], str)


def _edit_script() -> tuple[tuple[ToolCall, ...], ...]:
    call = ToolCall(id="c1", name="apply_file_diff", arguments=json.dumps({"path": "calc.py", "diff": DIFF}))
    return ((call,), ())


def _create_pending_job_via_exec(probe: EngineProbe) -> str:
    store = ConversationScopeStore(probe.data_root)
    catalog = ConversationCatalog(store)
    summary = catalog.create("conv-appr", title="Aprobar parche")
    scope = store.load(summary.conversation_id).open_as_project(probe.project, data_root=probe.data_root)
    scope = scope.with_permission_mode(PermissionMode.ASK.value)
    store.save(scope)

    with pytest.raises(SystemExit) as raised:
        cli.main(
            [
                "exec",
                "--conversation",
                summary.conversation_id,
                "--data-root",
                str(probe.data_root),
                "--json",
                EDIT_OBJECTIVE,
            ]
        )
    assert raised.value.code == 2
    return summary.conversation_id


# ───────────────────────── ayuda y seguridad de argv ─────────────────────────


def test_approvals_help_y_en_cli_general(capsys: pytest.CaptureFixture[str]) -> None:
    assert "approvals" in cli._CLI_COMMANDS
    code, out, err = _run_cli(["approvals", "--help"], capsys)
    assert code == 0 and err == ""
    for fragment in ("list", "show", "approve", "reject", "--token-stdin", "--json", "Codigos"):
        assert fragment in out

    code_root, out_root, _ = _run_cli(["--help"], capsys)
    assert code_root == 0 and "approvals" in out_root


@pytest.mark.parametrize(
    "bad_argv",
    [
        ["approvals", "approve", "jobs:1", "--token", "git push"],
        ["approvals", "approve", "jobs:1", "--token=git push"],
        ["approvals", "approve", "jobs:1", "--confirmation-token", "git push"],
        ["approvals", "approve", "jobs:1", "--strict-token", "git push"],
        ["approvals", "approve", "jobs:1", "--yes"],
        ["approvals", "approve", "jobs:1", "-y"],
        ["approvals", "approve", "jobs:1", "git push"],
        ["approvals", "reject", "mcp:1", "--token", "mcp tool"],
        ["approvals", "reject", "mcp:1", "--yes"],
    ],
)
def test_approvals_rechaza_token_o_autoaprobacion_en_argv(
    capsys: pytest.CaptureFixture[str], bad_argv: list[str]
) -> None:
    code_txt, out_txt, err_txt = _run_cli(bad_argv, capsys)
    assert code_txt == 2 and out_txt == "" and err_txt.strip()

    code_json, out_json, err_json = _run_cli([*bad_argv, "--json"], capsys)
    assert code_json == 2 and out_json == ""
    payload = json.loads(err_json)
    expected_cmd = bad_argv[1] if "--" not in bad_argv[2:] and bad_argv[1] in {"approve", "reject"} else "usage"
    if len(bad_argv) >= 4 and not bad_argv[3].startswith("-"):
        expected_cmd = bad_argv[1]
    else:
        expected_cmd = "usage"
    _assert_approval_envelope(payload, command=expected_cmd, ok=False, exit_code=2)
    assert payload["reason"] == "argv_token_forbidden"


# ───────────────────────── flujo real job: list, show (diff), approve/reject ─────────────────────────


def test_approvals_list_show_con_diff_y_approve_sin_tty_falla_cerrado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe", scripts=_edit_script(), response_text="Hecho.") as probe:
        conv_id = _create_pending_job_via_exec(probe)
        capsys.readouterr()

        # list
        code, out, err = _run_cli(["approvals", "list", "--data-root", str(probe.data_root), "--json"], capsys)
        assert code == 0 and err == ""
        listed = json.loads(out)
        _assert_approval_envelope(listed, command="list", ok=True, exit_code=0)
        assert listed["count"] == 1
        item = listed["items"][0]
        assert item["source"] == "jobs" and item["session_id"] == conv_id and item["actionable"] is True
        approval_id = item["id"]

        # show incluye diff
        code, out, err = _run_cli(
            ["approvals", "show", approval_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        shown = json.loads(out)
        _assert_approval_envelope(shown, command="show", ok=True, exit_code=0)
        assert shown["item"]["id"] == approval_id
        assert "a + b" in shown["item"]["diff"]

        # Sin TTY y sin --token-stdin falla cerrado aunque no sea confirm_strict y aunque stdin tenga basura
        monkeypatch.setattr("sys.stdin", io.StringIO("aprobar\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        code_closed, out_closed, err_closed = _run_cli(
            ["approvals", "approve", approval_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_closed == 2 and out_closed == ""
        assert json.loads(err_closed)["reason"] == "token_required"
        assert "a - b" in (probe.project / "calc.py").read_text(encoding="utf-8")

        # --token-stdin vacio falla cerrado
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        code_empty, out_empty, err_empty = _run_cli(
            ["approvals", "approve", approval_id, "--token-stdin", "--data-root", str(probe.data_root), "--json"],
            capsys,
        )
        assert code_empty == 2 and out_empty == ""
        assert json.loads(err_empty)["reason"] == "token_required"
        assert "a - b" in (probe.project / "calc.py").read_text(encoding="utf-8")

        # --token-stdin con decision explicita ejecuta la aprobacion en el bridge real
        monkeypatch.setattr("sys.stdin", io.StringIO("aprobar\n"))
        code_ok, out_ok, err_ok = _run_cli(
            ["approvals", "approve", approval_id, "--token-stdin", "--data-root", str(probe.data_root), "--json"],
            capsys,
        )
        assert code_ok == 0 and err_ok == ""
        approved = json.loads(out_ok)
        _assert_approval_envelope(approved, command="approve", ok=True, exit_code=0)
        assert approved["decision"] == "approved"
        assert "a + b" in (probe.project / "calc.py").read_text(encoding="utf-8")


def test_approvals_reject_job_cancela_sin_aplicar_cambio(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with EngineProbe(tmp_path / "probe", scripts=_edit_script(), response_text="Hecho.") as probe:
        _create_pending_job_via_exec(probe)
        capsys.readouterr()

        _, out_list, _ = _run_cli(["approvals", "list", "--data-root", str(probe.data_root), "--json"], capsys)
        approval_id = json.loads(out_list)["items"][0]["id"]

        code, out, err = _run_cli(
            ["approvals", "reject", approval_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        rejected = json.loads(out)
        _assert_approval_envelope(rejected, command="reject", ok=True, exit_code=0)
        assert rejected["decision"] == "rejected"
        assert "a - b" in (probe.project / "calc.py").read_text(encoding="utf-8")

        # Ya no queda pendiente
        _, out_after, _ = _run_cli(["approvals", "list", "--data-root", str(probe.data_root), "--json"], capsys)
        assert json.loads(out_after)["count"] == 0


# ───────────────────────── token estricto MCP (TTY y stdin) ─────────────────────────


def test_approvals_mcp_estricto_exige_token_humano_en_tty_y_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe") as probe:
        store = ConversationScopeStore(probe.data_root)
        catalog = ConversationCatalog(store)
        summary = catalog.create("conv-mcp", title="MCP estricto")
        scope = store.load(summary.conversation_id).open_as_project(probe.project, data_root=probe.data_root)
        store.save(scope)

        # Crea solicitud MCP estricta usando el Profile real de la conversacion
        engine = probe.make_engine(summary.conversation_id, probe.data_root)
        data_dir = Path(engine.project_context.profile.data_dir)
        broker = McpApprovalBroker(approvals_dir=data_dir / "mcp_approvals")
        pending = broker.create("deploy_prod", {"target": "prod"}, "high", "confirm_strict")
        engine.close()

        _, out_list, _ = _run_cli(["approvals", "list", "--data-root", str(probe.data_root), "--json"], capsys)
        items = json.loads(out_list)["items"]
        assert len(items) == 1 and items[0]["source"] == "mcp"
        approval_id = items[0]["id"]

        # show revela el token estricto solo para que el humano lo lea y lo teclee
        _, out_show, _ = _run_cli(
            ["approvals", "show", approval_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        shown_item = json.loads(out_show)["item"]
        assert shown_item["confirm_strict"] is True
        expected_token = shown_item["confirmation_token"]
        assert expected_token == "mcp deploy_prod"

        # Token incorrecto por stdin falla cerrado
        monkeypatch.setattr("sys.stdin", io.StringIO("mcp otro_tool\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        code_bad, out_bad, err_bad = _run_cli(
            ["approvals", "approve", approval_id, "--token-stdin", "--data-root", str(probe.data_root), "--json"],
            capsys,
        )
        assert code_bad == 2 and out_bad == ""
        assert json.loads(err_bad)["reason"] == "token_mismatch"
        persisted_bad = McpApprovalBroker(approvals_dir=data_dir / "mcp_approvals").get(pending.approval_id)
        assert persisted_bad is not None and persisted_bad.approved is False
        orig_bad = broker.get(pending.approval_id)
        assert orig_bad is not None and orig_bad.approved is False

        # TTY con token tecleado por el humano aprueba de verdad
        monkeypatch.setattr("sys.stdin", io.StringIO(f"{expected_token}\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        code_ok, out_ok, err_ok = _run_cli(
            ["approvals", "approve", approval_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_ok == 0 and err_ok == ""
        approved = json.loads(out_ok)
        _assert_approval_envelope(approved, command="approve", ok=True, exit_code=0)
        assert approved["decision"] == "approved"
        persisted_ok = McpApprovalBroker(approvals_dir=data_dir / "mcp_approvals").get(pending.approval_id)
        assert persisted_ok is not None and persisted_ok.approved is True
        orig_ok = broker.get(pending.approval_id)
        assert orig_ok is not None and orig_ok.approved is True


# ───────────────────────── lease ajeno ─────────────────────────


def test_approvals_informa_conversacion_hospedada_sin_robar_lease(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe") as probe:
        store = ConversationScopeStore(probe.data_root)
        catalog = ConversationCatalog(store)
        summary = catalog.create("conv-leased", title="Ocupada")
        lease = ConversationLease.acquire(probe.data_root, summary.conversation_id)
        try:
            code, out, err = _run_cli(["approvals", "list", "--data-root", str(probe.data_root), "--json"], capsys)
            assert code == 0 and err == ""
            payload = json.loads(out)
            assert summary.conversation_id in payload["hosted_conversations"]

            code_target, out_target, err_target = _run_cli(
                [
                    "approvals",
                    "list",
                    "--conversation",
                    summary.conversation_id,
                    "--data-root",
                    str(probe.data_root),
                    "--json",
                ],
                capsys,
            )
            assert code_target == 4 and out_target == ""
            err_payload = json.loads(err_target)
            _assert_approval_envelope(err_payload, command="list", ok=False, exit_code=4)
            assert err_payload["reason"] == "lease_busy"
            assert err_payload["hosted_elsewhere"] is True

            code_all_hosted, out_all, err_all = _run_cli(
                ["approvals", "show", "fake-id", "--data-root", str(probe.data_root), "--json"],
                capsys,
            )
            assert code_all_hosted == 4 and out_all == ""
            err_all_payload = json.loads(err_all)
            assert err_all_payload["reason"] == "lease_busy"
            assert summary.conversation_id in err_all_payload["hosted_conversations"]
        finally:
            lease.close()


def test_approvals_tty_sin_json_y_reject_mcp_sincroniza_broker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe") as probe:
        store = ConversationScopeStore(probe.data_root)
        catalog = ConversationCatalog(store)
        summary = catalog.create("conv-mcp-txt", title="MCP texto y reject")
        scope = store.load(summary.conversation_id).open_as_project(probe.project, data_root=probe.data_root)
        store.save(scope)

        engine = probe.make_engine(summary.conversation_id, probe.data_root)
        data_dir = Path(engine.project_context.profile.data_dir)
        broker = McpApprovalBroker(approvals_dir=data_dir / "mcp_approvals")
        pending_ok = broker.create("deploy_stage", {"target": "stage"}, "high", "confirm_strict")
        pending_rej = broker.create("drop_cache", {"target": "cache"}, "high", "confirm_strict")
        engine.close()

        _, out_list, _ = _run_cli(["approvals", "list", "--data-root", str(probe.data_root), "--json"], capsys)
        by_summary = {item["summary"]: item["id"] for item in json.loads(out_list)["items"]}
        id_ok = next(aid for text, aid in by_summary.items() if "deploy_stage" in text)
        id_rej = next(aid for text, aid in by_summary.items() if "drop_cache" in text)

        # Sin --json en TTY: detalles, riesgo y token salen por stderr; stdout solo resultado legible.
        monkeypatch.setattr("sys.stdin", io.StringIO("mcp deploy_stage\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        code_ok, out_ok, err_ok = _run_cli(["approvals", "approve", id_ok, "--data-root", str(probe.data_root)], capsys)
        assert code_ok == 0
        assert "Token estricto requerido: mcp deploy_stage" in err_ok
        assert "Teclea exactamente el token" in err_ok
        assert "Token estricto requerido" not in out_ok
        assert f"Aprobacion {id_ok}: approved" in out_ok
        synced_ok = broker.get(pending_ok.approval_id)
        assert synced_ok is not None and synced_ok.approved is True

        # reject con --token-stdin elimina el respaldo y broker.get/pending dejan de verlo como activo.
        monkeypatch.setattr("sys.stdin", io.StringIO("mcp drop_cache\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        code_rej, out_rej, err_rej = _run_cli(
            ["approvals", "reject", id_rej, "--token-stdin", "--data-root", str(probe.data_root), "--json"],
            capsys,
        )
        assert code_rej == 0 and err_rej == ""
        assert json.loads(out_rej)["decision"] == "rejected"
        assert broker.get(pending_rej.approval_id) is None
        assert broker.pending_snapshot() == ()
        assert all(row["approval_id"] != pending_rej.approval_id for row in broker.pending())


@pytest.mark.parametrize("outcome", ["needs_input", "validation_blocked", "partial", "unknown"])
def test_job_reports_failure_without_a_successful_product_outcome(outcome: str) -> None:
    from nexo.cli_approvals import _confirmed_decision
    from nexo.cli_sessions import CliOperationError

    events = [
        {"type": "ack", "conversation_id": "a", "id": "decision", "operation_id": "t2"},
        {"type": "turn.end", "conversation_id": "a", "turn_id": "t2", "status": "ok"},
        {"type": "turn.outcome", "conversation_id": "a", "turn_id": "t2", "outcome": outcome},
    ]
    with pytest.raises(CliOperationError, match="no confirmo"):
        _confirmed_decision("approve", events, "decision", "a", "approved")


@pytest.mark.parametrize("turn_status", ["cancelled", "awaiting_approval", "error", "unknown"])
def test_job_rejects_non_ok_terminal_turn_status(turn_status: str) -> None:
    from nexo.cli_approvals import _confirmed_decision, _decision_finished
    from nexo.cli_sessions import CliOperationError

    events = [
        {"type": "ack", "conversation_id": "a", "id": "decision", "operation_id": "t2"},
        {"type": "turn.end", "conversation_id": "a", "turn_id": "t2", "status": turn_status},
    ]
    assert _decision_finished("approve", events, "decision", "a")
    with pytest.raises(CliOperationError, match="no confirmo"):
        _confirmed_decision("approve", events, "decision", "a", "approved")


@pytest.mark.parametrize("result_status", ["opened", "approval_required", "rejected", "unknown", ""])
def test_mcp_action_requires_matching_confirmed_decision_status(result_status: str) -> None:
    from nexo.cli_approvals import _confirmed_decision
    from nexo.cli_sessions import CliOperationError

    events = [
        {
            "type": "approval.action.result",
            "conversation_id": "a",
            "id": "decision",
            "result": {"status": result_status},
        }
    ]
    with pytest.raises(CliOperationError, match="no confirmo"):
        _confirmed_decision("approval.action", events, "decision", "a", "approved")


def test_terminal_result_is_matched_to_the_accepted_operation() -> None:
    from nexo.cli_approvals import _decision_finished

    events = [
        {"type": "ack", "conversation_id": "a", "id": "decision", "operation_id": "t2"},
        {"type": "turn.end", "conversation_id": "a", "turn_id": "t1", "status": "ok"},
        {"type": "turn.end", "conversation_id": "b", "turn_id": "t2", "status": "ok"},
    ]
    assert not _decision_finished("approve", events, "decision", "a")


def test_plain_cli_output_shows_control_characters_as_literal_notation(capsys) -> None:
    from nexo.cli_sessions import emit_cli_output

    emit_cli_output({}, as_json=False, text="nota\x07\nsegunda linea", is_error=True)
    assert capsys.readouterr().err == "nota\\x07\nsegunda linea\n"
