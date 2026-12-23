"""Contratos JSON ``nexo.missions/1``, confirmacion de cancelacion y BridgeMultiplexer real."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import nexo.cli as cli
from nexo.bridge.mission_projection import MissionTracker
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_lease import ConversationLease
from nexo.conversation_scope import ConversationScopeStore
from tests.terminal_bridge_harness import EngineProbe
from tests.test_bridge_missions import INTENT


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    captured = capsys.readouterr()
    return int(raised.value.code or 0), captured.out, captured.err


def _assert_mission_envelope(payload: dict[str, Any], *, command: str, ok: bool, exit_code: int) -> None:
    assert payload["schema"] == "nexo.missions/1"
    assert payload["command"] == command
    assert payload["ok"] is ok
    assert payload["status"] == ("ok" if ok else "error")
    assert payload["exit_code"] == exit_code
    assert isinstance(payload["reason"], str)
    assert isinstance(payload["error"], str)


def _seed_mission(probe: EngineProbe, conversation_id: str, *, status: str = "blocked") -> tuple[str, str]:
    store = ConversationScopeStore(probe.data_root)
    catalog = ConversationCatalog(store)
    catalog.create(conversation_id, title="Mision CLI")
    scope = store.load(conversation_id).open_as_project(probe.project, data_root=probe.data_root)
    store.save(scope)

    engine = probe.make_engine(conversation_id, probe.data_root)
    try:
        tracker = MissionTracker(engine, conversation_id, "s16-seed", lambda _: None)
        mission = engine.mission_controller.create_mission("Corregir validacion", INTENT)
        mission = replace(
            mission,
            status=status,
            final_summary="## Resultado\nHallazgo verificado",
        )
        engine.mission_controller.save(mission)
        tracker.finish()
        runtime = engine.agent_runtime
        job = runtime.create_job(
            kind="task",
            objective="Corregir validacion",
            input_query="Corregir validacion",
            artifacts={
                "mission_id": mission.mission_id,
                "max_decision_steps": 12,
                "subagent_results": [
                    {"task_id": "s16-sub", "role": "review", "status": "completed", "summary": "Analisis listo"}
                ],
            },
        )
        job = replace(job, status=status)
        runtime.job_store.save(job)
        return mission.mission_id, job.job_id
    finally:
        engine.close()


# ───────────────────────── ayuda y errores ─────────────────────────


def test_missions_help_y_en_cli_general(capsys: pytest.CaptureFixture[str]) -> None:
    assert "missions" in cli._CLI_COMMANDS
    code, out, err = _run_cli(["missions", "--help"], capsys)
    assert code == 0 and err == ""
    for fragment in ("list", "show", "report", "resume", "cancel", "--yes", "--json", "Codigos"):
        assert fragment in out

    code_root, out_root, _ = _run_cli(["--help"], capsys)
    assert code_root == 0 and "missions" in out_root


@pytest.mark.parametrize("retired_flag", ["--force", "-f"])
def test_missions_flags_retirados_indican_reemplazo(capsys: pytest.CaptureFixture[str], retired_flag: str) -> None:
    code, out, err = _run_cli(["missions", "cancel", "mission_0123456789ab", retired_flag, "--json"], capsys)
    assert code == 2 and out == ""
    payload = json.loads(err)
    _assert_mission_envelope(payload, command="usage", ok=False, exit_code=2)
    assert payload["reason"] == "retired_flag"


@pytest.mark.parametrize(
    ("argv", "expected_command"),
    [
        (["missions", "--desconocido"], "usage"),
        (["missions", "desconocido"], "usage"),
        (["missions", "show"], "show"),
        (["missions", "show", "id-invalido"], "show"),
    ],
)
def test_missions_errores_de_uso_van_a_stderr_en_ambos_formatos(
    capsys: pytest.CaptureFixture[str], argv: list[str], expected_command: str
) -> None:
    code_txt, out_txt, err_txt = _run_cli(argv, capsys)
    assert code_txt == 2 and out_txt == "" and err_txt.strip()

    code_json, out_json, err_json = _run_cli([*argv, "--json"], capsys)
    assert code_json == 2 and out_json == ""
    payload = json.loads(err_json)
    _assert_mission_envelope(payload, command=expected_command, ok=False, exit_code=2)


# ───────────────────────── list / show / report / resume / cancel ─────────────────────────


def test_missions_list_show_report_resume_y_cancel_confirmado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe") as probe:
        mission_id, job_id = _seed_mission(probe, "conv-mision", status="blocked")

        # list
        code, out, err = _run_cli(["missions", "list", "--data-root", str(probe.data_root), "--json"], capsys)
        assert code == 0 and err == ""
        listed = json.loads(out)
        _assert_mission_envelope(listed, command="list", ok=True, exit_code=0)
        assert listed["count"] == 1
        assert listed["missions"][0]["mission_id"] == mission_id
        assert listed["missions"][0]["hosted_elsewhere"] is False

        # show
        code, out, err = _run_cli(
            ["missions", "show", mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        shown = json.loads(out)
        _assert_mission_envelope(shown, command="show", ok=True, exit_code=0)
        assert shown["mission"]["mission_id"] == mission_id
        assert shown["conversation_id"] == "conv-mision"
        assert shown["subagents"] is not None

        # report (texto y json)
        code_txt, out_txt, err_txt = _run_cli(
            ["missions", "report", mission_id, "--data-root", str(probe.data_root)], capsys
        )
        assert code_txt == 0 and err_txt == "" and mission_id in out_txt
        code, out, err = _run_cli(
            ["missions", "report", mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        reported = json.loads(out)
        _assert_mission_envelope(reported, command="report", ok=True, exit_code=0)
        assert reported["report"]["filename"] == f"nexo-mission-{mission_id}.md"
        assert mission_id in reported["report"]["content"]

        # resume
        code, out, err = _run_cli(
            ["missions", "resume", mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        resumed = json.loads(out)
        _assert_mission_envelope(resumed, command="resume", ok=True, exit_code=0)
        assert resumed["mission_id"] == mission_id and resumed["job_id"] == job_id

        # Sembrar mision independiente para cancel so resume's BridgeMultiplexer shutdown cannot pre-cancel it
        cancel_mission_id, _ = _seed_mission(probe, "conv-mision-cancel", status="blocked")

        # cancel sin TTY y sin --yes falla cerrado
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        code_closed, out_closed, err_closed = _run_cli(
            ["missions", "cancel", cancel_mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_closed == 2 and out_closed == ""
        assert json.loads(err_closed)["reason"] == "confirmation_required"

        # cancel en TTY con confirmacion equivocada aborta
        monkeypatch.setattr("sys.stdin", io.StringIO("no\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        code_abort, out_abort, err_abort = _run_cli(
            ["missions", "cancel", cancel_mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_abort == 1 and out_abort == ""
        assert json.loads(err_abort)["reason"] == "cancelled"

        # cancel con --yes ejecuta via BridgeMultiplexer
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        code_ok, out_ok, err_ok = _run_cli(
            ["missions", "cancel", cancel_mission_id, "--yes", "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_ok == 0 and err_ok == ""
        cancelled = json.loads(out_ok)
        _assert_mission_envelope(cancelled, command="cancel", ok=True, exit_code=0)
        assert cancelled["mission_status"] in {"cancelled", "cancel_requested"}


# ───────────────────────── proteccion de lease ─────────────────────────


def test_missions_respeta_lease_ajeno(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with EngineProbe(tmp_path / "probe") as probe:
        mission_id, _ = _seed_mission(probe, "conv-mision-lease", status="blocked")
        lease = ConversationLease.acquire(probe.data_root, "conv-mision-lease")
        try:
            code_list, out_list, err_list = _run_cli(
                ["missions", "list", "--data-root", str(probe.data_root), "--json"], capsys
            )
            assert code_list == 0 and err_list == ""
            assert json.loads(out_list)["missions"][0]["hosted_elsewhere"] is True

            for sub_argv in (
                ["show", mission_id],
                ["report", mission_id],
                ["resume", mission_id],
                ["cancel", mission_id, "--yes"],
            ):
                code, out, err = _run_cli(
                    ["missions", *sub_argv, "--data-root", str(probe.data_root), "--json"], capsys
                )
                assert code == 4 and out == ""
                payload = json.loads(err)
                _assert_mission_envelope(payload, command=sub_argv[0], ok=False, exit_code=4)
                assert payload["reason"] == "lease_busy"
                assert payload["hosted_elsewhere"] is True
        finally:
            lease.close()


def test_missions_cancel_tty_sin_json_envia_aviso_a_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe") as probe:
        mission_id, _ = _seed_mission(probe, "conv-mision-tty", status="blocked")

        monkeypatch.setattr("sys.stdin", io.StringIO(f"cancelar {mission_id}\n"))
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        code, out, err = _run_cli(["missions", "cancel", mission_id, "--data-root", str(probe.data_root)], capsys)
        assert code == 0
        assert "ATENCION:" in err and f"cancelar {mission_id}" in err
        assert f"cancelar {mission_id}" not in out
        assert f"Mision {mission_id} (cancel):" in out
