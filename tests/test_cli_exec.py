"""Bloque 4: ``nexo exec`` — codigos de salida, JSON limpio por stdout y progreso por stderr."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

import nexo.cli as cli
import nexo.cli_exec as cli_exec
from nexo.headless_turn import (
    EXIT_COMPLETED,
    EXIT_FAILED,
    EXIT_NEEDS_APPROVAL,
    EXIT_USAGE,
    SCHEMA,
    HeadlessToolCall,
    HeadlessTurnResult,
)
from nexo.workspace_diff import WorkspaceChange, WorkspaceDiff


def _result(status: str = "completed", code: int = EXIT_COMPLETED, **kwargs: Any) -> HeadlessTurnResult:
    return HeadlessTurnResult(status=status, exit_code=code, response=kwargs.pop("response", "hecho"), **kwargs)


class _Recorder:
    """Sustituye a run_headless_turn: guarda los argumentos y devuelve un resultado fijo."""

    def __init__(self, result: HeadlessTurnResult) -> None:
        self.result = result
        self.calls: list[tuple[Path, str, dict[str, Any]]] = []

    def __call__(self, workspace: Path, objective: str, **kwargs: Any) -> HeadlessTurnResult:
        self.calls.append((Path(workspace), objective, kwargs))
        progress = kwargs.get("on_progress")
        if progress is not None:
            from nexo.contracts import ProgressUpdate

            progress(ProgressUpdate(stage="tool_loop", message="Ejecutando read_file (1/8)...", iteration=1))
        return self.result


def _main(monkeypatch: pytest.MonkeyPatch, argv: list[str], result: HeadlessTurnResult | None = None):
    recorder = _Recorder(result or _result())
    monkeypatch.setattr(cli_exec, "run_headless_turn", recorder)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["exec", *argv])
    return exit_info.value.code, recorder


# ───────────────────────── codigos de salida ─────────────────────────


@pytest.mark.parametrize(
    ("status", "code"),
    [("completed", 0), ("failed", 1), ("timeout", 1), ("needs_approval", 2), ("error", 3)],
)
def test_el_codigo_de_salida_es_el_del_resultado(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], status: str, code: int
) -> None:
    exit_code, _ = _main(monkeypatch, ["hola", "--json"], _result(status, code))

    assert exit_code == code
    assert json.loads(capsys.readouterr().out)["exit_code"] == code


def test_las_constantes_de_salida_son_las_documentadas() -> None:
    assert (EXIT_COMPLETED, EXIT_FAILED, EXIT_NEEDS_APPROVAL, EXIT_USAGE) == (0, 1, 2, 3)


# ───────────────────────── JSON ─────────────────────────


def test_json_es_el_unico_contenido_de_stdout_y_el_progreso_va_a_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _main(monkeypatch, ["arregla el test", "--json"])

    out, err = capsys.readouterr()
    payload = json.loads(out)  # parseable de principio a fin: sin ruido
    assert payload["schema"] == SCHEMA == "nexo.exec/1" and payload["status"] == "completed"
    assert "[exec] Ejecutando read_file (1/8)..." in err
    assert "[exec]" not in out


def test_egress_notice_precedes_turn_and_is_structured_in_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run_turn(*_args: object, **kwargs: Any) -> HeadlessTurnResult:
        out, err = capsys.readouterr()
        assert out == ""
        assert "URLs de documentacion y consultas de paquetes" in err
        return _result(network_access=kwargs["network_access"])

    monkeypatch.setattr(cli_exec, "run_headless_turn", run_turn)

    assert cli_exec.run_exec_cli(["hola", "--web", "docs", "--json"]) == EXIT_COMPLETED
    payload = json.loads(capsys.readouterr().out)
    assert payload["egress_notice"]["channel"] == "web"
    assert payload["egress_notice"]["level"] == "docs"


def test_el_json_lleva_herramientas_cambios_y_pendientes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _result(
        "needs_approval",
        EXIT_NEEDS_APPROVAL,
        reason="tool_approval",
        tools=(HeadlessToolCall("apply_file_diff", "blocked", False, 11, {"path": "a.py"}),),
        changes=WorkspaceDiff(changes=(WorkspaceChange("a.py", "modified", "-x\n+y"),), paths=("a.py",), text="-x\n+y"),
        pending={"kind": "tool", "blocked_tools": ["apply_file_diff"]},
    )

    _main(monkeypatch, ["--json", "edita"], result)
    payload = json.loads(capsys.readouterr().out)

    assert payload["tools"] == [
        {"name": "apply_file_diff", "status": "blocked", "ok": False, "duration_ms": 11, "args": {"path": "a.py"}}
    ]
    assert payload["changes"]["paths"] == ["a.py"] and payload["changes"]["kinds"] == {"a.py": "modified"}
    assert payload["changes"]["diff"] == "-x\n+y"
    assert payload["pending"] == {"kind": "tool", "blocked_tools": ["apply_file_diff"]}


def test_los_errores_de_uso_tambien_dan_json_con_codigo_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code, recorder = _main(monkeypatch, ["--json", "--mode", "turbo", "hola"])

    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert exit_code == EXIT_USAGE == payload["exit_code"]
    assert (payload["schema"], payload["status"], payload["reason"]) == (SCHEMA, "error", "usage")
    assert "Argumentos invalidos" in payload["error"] and "turbo" in payload["error"]
    assert recorder.calls == [] and err == ""


# ───────────────────────── uso ─────────────────────────


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["   "],
        ["hola", "--mode", "turbo"],
        ["hola", "--effort", "extremo"],
        ["hola", "--permission", "todo"],
        ["hola", "--web", "internet"],
        ["hola", "--timeout", "mucho"],
        ["hola", "--desconocida"],
        ["hola", "--workspace"],
    ],
)
def test_argumentos_invalidos_dan_codigo_3_sin_ejecutar_nada(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    exit_code, recorder = _main(monkeypatch, argv)

    out, err = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert recorder.calls == [] and out == ""
    assert "Argumentos invalidos" in err and err.rstrip().endswith("[--data-root DIR] [--json]")


def test_la_ayuda_sale_con_cero_y_documenta_los_codigos(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code, recorder = _main(monkeypatch, ["--help"])

    out = capsys.readouterr().out
    assert exit_code == 0 and recorder.calls == []
    for fragment in (
        "--workspace",
        "--mode",
        "--effort",
        "--permission",
        "--web",
        "--timeout",
        "--json",
        "0 completado",
    ):
        assert fragment in out


def test_los_argumentos_llegan_al_runner(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    exit_code, recorder = _main(
        monkeypatch,
        [
            "--workspace", str(tmp_path), "--mode", "revision", "--effort", "high", "--permission", "accept_edits",
            "--web", "docs", "--timeout", "90.5", "--model", "ollama:qwen2.5:7b", "--data-root", str(tmp_path / "d"),
            "arregla", "el", "test",
        ],
    )  # fmt: skip

    workspace, objective, kwargs = recorder.calls[0]
    assert workspace == tmp_path and objective == "arregla el test"  # las palabras sueltas forman el objetivo
    assert kwargs["mode"] == "revision" and kwargs["effort"] == "high" and kwargs["permission"] == "accept_edits"
    assert kwargs["network_access"] == "docs" and kwargs["timeout"] == 90.5
    assert kwargs["model_target"] == "ollama:qwen2.5:7b" and kwargs["data_root"] == tmp_path / "d"
    assert exit_code == 0 and capsys.readouterr().out


def test_los_valores_por_defecto(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)

    _, recorder = _main(monkeypatch, ["hola"])

    workspace, _, kwargs = recorder.calls[0]
    assert workspace == Path.cwd()
    assert (kwargs["mode"], kwargs["effort"], kwargs["permission"], kwargs["network_access"]) == (
        "programacion", "medium", "ask", "off"
    )  # fmt: skip
    assert kwargs["timeout"] == 600 and kwargs["model_target"] == "auto" and kwargs["data_root"] is None
    assert "register_project" not in kwargs  # el CLI siempre respeta el limite de repos activos


def test_el_objetivo_puede_leerse_de_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("  objetivo largo\ncon dos lineas  \n"))

    _, recorder = _main(monkeypatch, ["-"])

    assert recorder.calls[0][1] == "objetivo largo\ncon dos lineas"


def test_un_objetivo_que_empieza_por_guion_necesita_dos_guiones(monkeypatch: pytest.MonkeyPatch) -> None:
    _, recorder = _main(monkeypatch, ["--json", "--", "--no-es-una-opcion"])

    assert recorder.calls[0][1] == "--no-es-una-opcion"


# ───────────────────────── salida humana ─────────────────────────


def test_el_resumen_legible_incluye_respuesta_cambios_y_pendientes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _result(
        "needs_approval",
        EXIT_NEEDS_APPROVAL,
        reason="web_taint",
        response="Bloqueado por contaminacion web",
        model="qwen2.5:7b",
        tools=(HeadlessToolCall("docs_fetch", "ok", True),),
        changes=WorkspaceDiff(changes=(WorkspaceChange("a.py", "added", "+x"),), paths=("a.py",), text="+x"),
        validation={"tests_ran": True, "tests_passed": False},
        pending={"kind": "web_taint"},
        usage={"latency_ms": 2500},
    )

    _main(monkeypatch, ["hola"], result)
    out = capsys.readouterr().out

    assert out.startswith("nexo exec: needs_approval (codigo 2) - web_taint | qwen2.5:7b | 2.5 s")
    for fragment in ("Bloqueado por contaminacion web", "Herramientas (1): docs_fetch", "Cambios (1): a.py (added)", "+x",
                     "Pruebas: fallaron", 'Pendiente de aprobacion: {"kind": "web_taint"}'):  # fmt: skip
        assert fragment in out


def test_el_diff_largo_se_recorta_en_modo_humano(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    big = "+" + "x" * 9000
    result = _result(changes=WorkspaceDiff(changes=(WorkspaceChange("a.py", "added", big),), paths=("a.py",), text=big))

    _main(monkeypatch, ["hola"], result)
    out = capsys.readouterr().out

    assert "[diff recortado; usa --json para el completo]" in out and len(out) < 6000


# ───────────────────────── integracion con el CLI general ─────────────────────────


def test_exec_figura_en_la_ayuda_general_y_como_comando_conocido(capsys: pytest.CaptureFixture[str]) -> None:
    assert "exec" in cli._CLI_COMMANDS
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])

    assert exit_info.value.code == 0
    assert 'exec "<objetivo>"' in capsys.readouterr().out


# ───────────────────────── --conversation (BridgeMultiplexer real) ─────────────────────────


def test_exec_con_conversation_ejecuta_turno_sobre_bridge_y_conserva_esquema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore
    from tests.terminal_bridge_harness import EngineProbe

    with EngineProbe(tmp_path / "probe", response_text="turno en conversacion existente") as probe:
        store = ConversationScopeStore(probe.data_root)
        catalog = ConversationCatalog(store)
        summary = catalog.create("conv-exec", title="Conversacion existente")
        scope = store.load(summary.conversation_id).open_as_project(probe.project, data_root=probe.data_root)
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
                    "continua la tarea",
                ]
            )
        assert raised.value.code == 0
        out, err = capsys.readouterr()
        payload = json.loads(out)
        assert payload["schema"] == SCHEMA == "nexo.exec/1"
        assert payload["status"] == "completed"
        assert payload["exit_code"] == 0
        assert payload["conversation_id"] == summary.conversation_id
        assert payload["response"] == "turno en conversacion existente"
        assert payload["egress_policy"]["effective_web_level"] == scope.network_access
        assert "[exec]" in err


def test_exec_con_conversation_respeta_lease_sin_robar(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_lease import ConversationLease
    from nexo.conversation_scope import ConversationScopeStore

    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    summary = catalog.create("conv-busy", title="En uso")
    lease = ConversationLease.acquire(data_root, summary.conversation_id)
    try:
        with pytest.raises(SystemExit) as raised:
            cli.main(
                [
                    "exec",
                    "--conversation",
                    summary.conversation_id,
                    "--data-root",
                    str(data_root),
                    "--json",
                    "hola",
                ]
            )
        assert raised.value.code == EXIT_USAGE
        payload = json.loads(capsys.readouterr().out)
        assert payload["schema"] == SCHEMA
        assert payload["status"] == "error"
        assert payload["exit_code"] == EXIT_USAGE
        assert raised.value.code == payload["exit_code"] == EXIT_USAGE == 3
        assert payload["reason"] == "lease_busy"
        assert payload["conversation_id"] == summary.conversation_id
    finally:
        lease.close()


def test_exec_con_conversation_inexistente_o_archivada_falla_cerrado(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore

    data_root = tmp_path / "datos"
    catalog = ConversationCatalog(ConversationScopeStore(data_root))
    archived = catalog.create("conv-arch", title="Archivada")
    catalog.archive(archived.conversation_id)

    for cid, expected_reason in (("no-existe", "not_found"), ("conv-arch", "archived")):
        with pytest.raises(SystemExit) as raised:
            cli.main(["exec", "--conversation", cid, "--data-root", str(data_root), "--json", "hola"])
        assert raised.value.code == EXIT_USAGE
        payload = json.loads(capsys.readouterr().out)
        assert payload["schema"] == SCHEMA
        assert payload["status"] == "error"
        assert payload["reason"] == expected_reason
