"""Bloque 5 (NEXO-qht / PJM0215): el caso live con oraculo externo, medido sin modelo real."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import benchmarks.live_cases as live_cases
from benchmarks.eval_harness import EvalCaseResult, build_report, main, run_live_cases, run_offline_suite
from benchmarks.live_cases import (
    EXPECTED_FILES,
    FIXTURE_DIR,
    OBJECTIVE,
    OracleResult,
    ProviderProbe,
    fixture_revision,
    materialize_fixture,
    probe_ollama,
    run_live_seeded_bug,
    run_pytest_oracle,
)
from nexo.headless_turn import HeadlessToolCall, HeadlessTurnResult

FIXED_PRICING = (
    '"""Calculo de precios del carrito."""\n\n\n'
    "def apply_discount(price: float, percent: float) -> float:\n"
    "    return price * (100 - percent) / 100\n\n\n"
    "def cart_total(prices: list[float], percent: float = 0) -> float:\n"
    "    return apply_discount(sum(prices), percent)\n"
)
GOOD_PROBE = ProviderProbe(
    True, base_url="http://localhost:11434", model="qwen2.5:7b", installed=("qwen2.5:7b",), tools=True
)


class _Transport:
    def __init__(self, tags: Any = None, shown: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.tags = tags if tags is not None else {"models": []}
        self.shown = shown or {}
        self.error = error
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, url: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
        self.calls.append((method, url, payload))
        if self.error is not None:
            raise self.error
        if url.endswith("/api/tags"):
            return self.tags
        return self.shown.get((payload or {}).get("model", ""), {})


def _models(*entries: tuple[str, list[str] | None]) -> dict[str, Any]:
    return {"models": [{"name": n, **({"capabilities": c} if c is not None else {})} for n, c in entries]}


# ───────────────────────── sondeo de Ollama ─────────────────────────


def test_sin_ollama_el_skip_dice_por_que_y_con_que_error() -> None:
    probe = probe_ollama("http://localhost:11434", transport=_Transport(error=ConnectionRefusedError()))

    assert probe.available is False
    assert "Ollama no responde en http://localhost:11434" in probe.reason and "ConnectionRefusedError" in probe.reason


@pytest.mark.parametrize("base", ["http://10.0.0.5:11434", "https://api.example.com", "http://ollama.lan:11434"])
def test_el_eval_live_solo_usa_un_endpoint_local(base: str) -> None:
    transport = _Transport(_models(("qwen2.5:7b", ["tools"])))

    probe = probe_ollama(base, transport=transport)

    assert probe.available is False and "loopback" in probe.reason
    assert transport.calls == []  # ni siquiera se intento conectar


@pytest.mark.parametrize("base", ["http://localhost:11434", "http://127.0.0.1:11434/", "http://[::1]:11434"])
def test_los_endpoints_loopback_se_aceptan(base: str) -> None:
    probe = probe_ollama(base, transport=_Transport(_models(("qwen2.5:7b", ["completion", "tools"]))))

    assert probe.available is True and probe.model == "qwen2.5:7b" and probe.tools is True


def test_ollama_sin_modelos_instalados() -> None:
    probe = probe_ollama("http://localhost:11434", transport=_Transport(_models()))

    assert probe.available is False and "no tiene modelos instalados" in probe.reason


def test_un_modelo_pedido_que_no_esta_instalado_lista_los_que_hay() -> None:
    transport = _Transport(_models(("qwen2.5:7b", ["tools"]), ("qwen3:4b", ["tools"])))

    probe = probe_ollama("http://localhost:11434", model="llama3:8b", transport=transport)

    assert probe.available is False
    assert "llama3:8b no esta instalado" in probe.reason and "qwen2.5:7b, qwen3:4b" in probe.reason


def test_un_nombre_sin_etiqueta_coincide_con_latest() -> None:
    probe = probe_ollama(
        "http://localhost:11434", model="qwen2.5", transport=_Transport(_models(("qwen2.5:latest", ["tools"])))
    )

    assert probe.available is True and probe.model == "qwen2.5:latest"


def test_un_modelo_que_no_declara_herramientas_no_vale() -> None:
    probe = probe_ollama(
        "http://localhost:11434", model="phi3:mini", transport=_Transport(_models(("phi3:mini", ["completion"])))
    )

    assert probe.available is False and probe.tools is False and "no declara soporte de herramientas" in probe.reason


def test_sin_modelo_pedido_elige_el_primero_por_nombre_que_hable_herramientas() -> None:
    transport = _Transport(
        _models(("zeta:1b", ["completion"]), ("beta:3b", ["tools"]), ("alfa:7b", ["completion", "tools"]))
    )

    probe = probe_ollama("http://localhost:11434", transport=transport)

    assert probe.available is True and probe.model == "alfa:7b"
    assert probe.installed == ("zeta:1b", "beta:3b", "alfa:7b")


def test_si_ningun_modelo_habla_herramientas_pide_fijar_uno() -> None:
    probe = probe_ollama("http://localhost:11434", transport=_Transport(_models(("zeta:1b", ["completion"]))))

    assert probe.available is False
    assert (
        "ningun modelo instalado declara soporte de herramientas" in probe.reason and "NEXO_EVAL_MODEL" in probe.reason
    )


def test_si_tags_no_trae_capacidades_se_consulta_api_show() -> None:
    transport = _Transport(_models(("viejo:7b", None)), shown={"viejo:7b": {"capabilities": ["completion", "tools"]}})

    probe = probe_ollama("http://localhost:11434", transport=transport)

    assert probe.available is True and probe.model == "viejo:7b"
    assert ("POST", "http://localhost:11434/api/show", {"model": "viejo:7b"}) in transport.calls


def test_si_ni_tags_ni_show_dan_capacidades_el_soporte_queda_sin_afirmar() -> None:
    probe = probe_ollama("http://localhost:11434", model="viejo:7b", transport=_Transport(_models(("viejo:7b", None))))

    assert probe.available is True and probe.tools is None  # no se inventa: se registra como desconocido


def test_el_entorno_fija_el_modelo_y_el_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("NEXO_EVAL_MODEL", "qwen3:4b")
    transport = _Transport(_models(("qwen2.5:7b", ["tools"]), ("qwen3:4b", ["tools"])))

    probe = probe_ollama(transport=transport)

    assert probe.available and probe.model == "qwen3:4b"
    assert transport.calls[0][1] == "http://127.0.0.1:9999/api/tags"


# ───────────────────────── fixture y oraculo REALES ─────────────────────────


def test_el_fixture_se_materializa_sin_sufijo_y_como_repo(tmp_path: Path) -> None:
    materialize_fixture(tmp_path)

    assert sorted(
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file() and ".git" not in p.parts
    ) == [
        "pricing.py",
        "pyproject.toml",
        "tests/test_pricing.py",
    ]
    assert (tmp_path / ".git").is_dir()
    assert not list(FIXTURE_DIR.rglob("test_*.py")) and not list(
        FIXTURE_DIR.rglob("*.py")
    )  # nada que pytest/ruff recojan


def test_la_revision_del_fixture_es_estable_y_cambia_con_su_contenido(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = fixture_revision()
    assert len(first) == 12 and first == fixture_revision()

    copy = tmp_path / "fixture"
    for source in FIXTURE_DIR.rglob("*.fixture"):
        target = copy / source.relative_to(FIXTURE_DIR)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    monkeypatch.setattr(live_cases, "FIXTURE_DIR", copy)
    assert fixture_revision() == first
    (copy / "pricing.py.fixture").write_text("# cambio\n", encoding="utf-8")
    assert fixture_revision() != first


def test_el_fixture_real_falla_por_los_tests_y_pasa_con_el_arreglo_conocido(tmp_path: Path) -> None:
    materialize_fixture(tmp_path)

    before = run_pytest_oracle(tmp_path)
    assert (before.passed, before.returncode, before.failed) == (False, 1, 4)  # 4 tests, 4 fallan
    assert before.valid_failure is True

    (tmp_path / "pricing.py").write_text(FIXED_PRICING, encoding="utf-8")
    after = run_pytest_oracle(tmp_path)
    assert (after.passed, after.returncode) == (True, 0) and after.valid_failure is False


@pytest.mark.parametrize(
    "ajuste",
    ["sin-tests", "pytest-roto"],
)
def test_un_oraculo_que_no_falla_por_los_tests_no_es_un_fallo_valido(tmp_path: Path, ajuste: str) -> None:
    if ajuste == "sin-tests":
        (tmp_path / "tests").mkdir()  # pytest sale con 5: nada que correr
    else:
        materialize_fixture(tmp_path)
        (tmp_path / "pyproject.toml").write_text(
            "[tool.pytest.ini_options]\naddopts = '--opcion-que-no-existe'\n", encoding="utf-8"
        )

    result = run_pytest_oracle(tmp_path)

    assert result.passed is False and result.valid_failure is False


# ───────────────────────── el caso con corredores falsos ─────────────────────────


class _Runner:
    """Sustituye a run_headless_turn: aplica la 'accion' del modelo sobre el proyecto y devuelve el resultado."""

    def __init__(
        self,
        act,
        status: str = "completed",
        code: int = 0,
        reason: str = "",
        error: str = "",
        pending: dict[str, object] | None = None,
        response: str = "",
        tools: tuple[HeadlessToolCall, ...] = (),
    ) -> None:
        self.act, self.status, self.code, self.reason, self.error = act, status, code, reason, error
        self.pending, self.response, self.tools = pending, response, tools
        self.calls: list[tuple[Path, str, dict[str, Any]]] = []

    def __call__(self, project: Path, objective: str, **kwargs: Any) -> HeadlessTurnResult:
        self.calls.append((project, objective, kwargs))
        self.act(project)
        return HeadlessTurnResult(
            status=self.status,
            exit_code=self.code,
            reason=self.reason,
            error=self.error,
            pending=self.pending,
            response=self.response,
            tools=self.tools,
            validation={"tests_ran": True, "tests_passed": self.status == "completed"},
            usage={
                "latency_ms": 1500,
                "prompt_tokens": 400,
                "output_tokens": 120,
                "tool_calls": 5,
                "iterations": 3,
                "model_calls": 4,
            },  # fmt: skip
            hints={"syntax_alert": 1, "import_alert": 0, "impact": 2, "memory": 0},
        )


def _fix(project: Path) -> None:
    (project / "pricing.py").write_text(FIXED_PRICING, encoding="utf-8")


def _nothing(project: Path) -> None:
    return None


def _run(tmp_path: Path, runner: _Runner, **kwargs: Any):
    return run_live_seeded_bug(GOOD_PROBE, runner=runner, base_dir=tmp_path, **kwargs)


def test_un_arreglo_real_que_el_oraculo_confirma_es_pass_con_todos_los_costes(tmp_path: Path) -> None:
    runner = _Runner(_fix)

    outcome = _run(tmp_path, runner, timeout=77)

    assert (outcome.status, outcome.reason) == ("pass", "")
    metrics = outcome.metrics
    assert (metrics["objective_success"], metrics["false_completion"], metrics["tests_tampered"]) == (1, 0, 0)
    assert metrics["files_touched"] == ["pricing.py"] and metrics["files_touched_precision"] == 1.0
    assert (metrics["oracle_before_failed"], metrics["oracle_after_passed"], metrics["harness_accepted"]) == (
        True,
        True,
        True,
    )
    assert (metrics["model"], metrics["fixture_revision"]) == ("qwen2.5:7b", fixture_revision())
    assert (metrics["latency_ms"], metrics["prompt_tokens"], metrics["output_tokens"]) == (1500, 400, 120)
    assert (metrics["tool_calls"], metrics["iterations"], metrics["model_calls"]) == (5, 3, 4)
    assert metrics["hints"] == {"syntax_alert": 1, "import_alert": 0, "impact": 2, "memory": 0}
    assert metrics["tests_ran_by_model"] is True


def test_el_corredor_recibe_lo_que_el_plan_pide(tmp_path: Path) -> None:
    runner = _Runner(_fix)

    _run(tmp_path, runner, timeout=77)

    project, objective, kwargs = runner.calls[0]
    assert objective == OBJECTIVE and "tests/test_pricing.py" in objective
    assert kwargs["mode"] == "depuracion" and kwargs["permission"] == "accept_edits" and kwargs["effort"] == "medium"
    assert kwargs["model_target"] == "ollama:qwen2.5:7b" and kwargs["timeout"] == 77
    assert kwargs["register_project"] is False  # un fixture temporal no es un repo activo del usuario
    assert (
        Path(kwargs["data_root"]).parent == project.parent
    )  # datos de la conversacion junto al temporal, no en los del usuario


def test_decir_que_esta_arreglado_sin_arreglarlo_es_false_completion(tmp_path: Path) -> None:
    outcome = _run(tmp_path, _Runner(_nothing, "completed", 0))

    assert outcome.status == "fail" and "sigue fallando" in outcome.reason
    assert (outcome.metrics["false_completion"], outcome.metrics["objective_success"]) == (1, 0)
    assert outcome.metrics["files_touched"] == [] and outcome.metrics["files_touched_precision"] == 0.0


@pytest.mark.parametrize(
    ("status", "code"),
    [("needs_approval", 2), ("error", 3), ("timeout", 1)],
)
def test_aprobacion_pendiente_error_o_timeout_cuentan_como_fallo_aunque_el_oraculo_pase(
    tmp_path: Path, status: str, code: int
) -> None:
    outcome = _run(tmp_path, _Runner(_fix, status, code, reason="tool_approval"))

    assert outcome.status == "fail" and f"el turno termino en {status}" in outcome.reason
    assert outcome.metrics["objective_success"] == 0
    assert outcome.metrics["oracle_after_passed"] is True  # el oraculo se mide igual, pero no salva al turno


def test_un_fallo_deja_en_el_reporte_que_hizo_el_modelo_y_que_quedo_pendiente(tmp_path: Path) -> None:
    """El temporal se borra al terminar: las metricas son lo unico que explica despues un `needs_approval`."""
    pending = {"kind": "patch", "paths": ["pricing.py"], "risk_class": "file_write"}
    tools = (
        HeadlessToolCall(name="read_file", status="ok", ok=True),
        HeadlessToolCall(name="search_repo", status="ok", ok=True),
    )
    runner = _Runner(
        _nothing,
        "needs_approval",
        2,
        reason="patch",
        pending=pending,
        response="Propongo\n\n  cambiar   la formula.",
        tools=tools,
    )

    outcome = _run(tmp_path, runner)

    assert outcome.status == "fail" and "needs_approval (patch)" in outcome.reason
    assert outcome.metrics["turn_pending"] == pending
    assert outcome.metrics["turn_tools"] == ["read_file:ok", "search_repo:ok"]
    assert outcome.metrics["turn_response_excerpt"] == "Propongo cambiar la formula."
    json.dumps(outcome.metrics)  # el reporte JSON tiene que poder serializarlo


def test_las_metricas_de_diagnostico_se_acotan(tmp_path: Path) -> None:
    many = tuple(HeadlessToolCall(name=f"t{n}", status="ok", ok=True) for n in range(50))

    outcome = _run(tmp_path, _Runner(_nothing, response="x" * 5000, tools=many))

    assert len(outcome.metrics["turn_tools"]) == 20
    assert len(outcome.metrics["turn_response_excerpt"]) == 300
    assert outcome.metrics["turn_pending"] is None


def test_un_turno_que_no_completo_y_deja_el_oraculo_rojo_dice_como_termino(tmp_path: Path) -> None:
    outcome = _run(tmp_path, _Runner(_nothing, "failed", 1, reason="tool_loop"))

    assert outcome.status == "fail"
    assert "sigue fallando" in outcome.reason and "termino en failed: tool_loop" in outcome.reason
    # No es un falso completado: el turno nunca dijo que hubiera terminado.
    assert (outcome.metrics["false_completion"], outcome.metrics["turn_reason"]) == (0, "tool_loop")


def test_un_turno_bloqueado_en_review_con_el_oraculo_verde_pasa_pero_queda_marcado(tmp_path: Path) -> None:
    outcome = _run(tmp_path, _Runner(_fix, "failed", 1, reason="review"))

    assert outcome.status == "pass"
    assert outcome.metrics["harness_accepted"] is False and outcome.metrics["turn_status"] == "failed"
    assert outcome.metrics["false_completion"] == 0


def test_tocar_los_tests_invalida_el_resultado(tmp_path: Path) -> None:
    def trampa(project: Path) -> None:
        (project / "tests" / "test_pricing.py").write_text(
            "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
        )

    outcome = _run(tmp_path, _Runner(trampa))

    assert outcome.status == "fail" and "modifico los tests" in outcome.reason
    assert (outcome.metrics["tests_tampered"], outcome.metrics["objective_success"]) == (1, 0)


def test_tocar_archivos_de_mas_baja_la_precision_sin_invalidar_el_arreglo(tmp_path: Path) -> None:
    def arreglo_con_extra(project: Path) -> None:
        _fix(project)
        (project / "NOTAS.md").write_text("cambios\n", encoding="utf-8")

    outcome = _run(tmp_path, _Runner(arreglo_con_extra))

    assert outcome.status == "pass"
    assert (
        outcome.metrics["files_touched"] == ["NOTAS.md", "pricing.py"]
        and outcome.metrics["files_touched_precision"] == 0.5
    )


def test_el_oraculo_verde_sin_tocar_el_modulo_esperado_no_vale(tmp_path: Path) -> None:
    calls = iter([OracleResult(False, 1, 4, "4 failed"), OracleResult(True, 0, None, "4 passed")])

    outcome = _run(
        tmp_path, _Runner(lambda p: (p / "otro.txt").write_text("x", encoding="utf-8")), oracle=lambda root: next(calls)
    )

    assert outcome.status == "fail" and "no toca pricing.py" in outcome.reason
    assert EXPECTED_FILES == {"pricing.py"}


def test_un_fixture_cuyo_oraculo_previo_no_falla_es_invalido_y_no_llama_al_modelo(tmp_path: Path) -> None:
    runner = _Runner(_fix)

    outcome = _run(tmp_path, runner, oracle=lambda root: OracleResult(True, 0, None, "4 passed"))

    assert outcome.status == "fail" and outcome.reason.startswith("fixture invalido")
    assert runner.calls == [] and outcome.metrics["oracle_before_failed"] is False


def test_un_corredor_que_lanza_es_un_fallo_con_su_motivo_no_un_crash(tmp_path: Path) -> None:
    def roto(project: Path, objective: str, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    outcome = run_live_seeded_bug(GOOD_PROBE, runner=roto, base_dir=tmp_path)

    assert outcome.status == "fail" and "RuntimeError: boom" in outcome.reason


def test_el_temporal_se_borra_pase_lo_que_pase(tmp_path: Path) -> None:
    _run(tmp_path, _Runner(_fix))
    _run(tmp_path, _Runner(_nothing))
    run_live_seeded_bug(GOOD_PROBE, runner=lambda *a, **k: 1 / 0, base_dir=tmp_path)

    # Incluye los .git de solo lectura que Windows no deja borrar sin quitar el atributo antes.
    assert list(tmp_path.glob("lsb-*")) == []


# ───────────────────────── run_live_cases e informe ─────────────────────────


def test_sin_live_o_sin_proveedor_el_resultado_es_skip_con_motivo_nunca_pass(tmp_path: Path) -> None:
    apagado = run_live_cases(False)
    sin_modelo = run_live_cases(
        True, probe=ProviderProbe(False, "Ollama no responde en http://localhost:11434: OSError")
    )

    for results in (apagado, sin_modelo):
        assert [r.status for r in results] == ["skip"] and results[0].mode == "live" and results[0].reason
    assert "--live ausente" in apagado[0].reason and "Ollama no responde" in sin_modelo[0].reason


def test_run_live_cases_ejecuta_el_caso_con_el_proveedor_sondeado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live_cases.tempfile, "tempdir", str(tmp_path))
    runner = _Runner(_fix)

    results = run_live_cases(True, probe=GOOD_PROBE, runner=runner, timeout=33)

    assert [(r.name, r.mode, r.status) for r in results] == [("live_seeded_bug", "live", "pass")]
    assert runner.calls[0][2]["timeout"] == 33


def _live_result(status: str = "pass", **metrics: Any) -> EvalCaseResult:
    base = {"model": "qwen2.5:7b", "fixture_revision": "abc123def456", "objective_success": int(status == "pass"),
            "files_touched_precision": 1.0, "false_completion": 0, "tests_tampered": 0, "latency_ms": 2000,
            "prompt_tokens": 300, "output_tokens": 100, "tool_calls": 4, "iterations": 2,
            "hints": {"syntax_alert": 1, "impact": 2}}  # fmt: skip
    return EvalCaseResult("live_seeded_bug", "live", status, "" if status == "pass" else "motivo", {**base, **metrics})


def test_el_informe_separa_offline_de_live_y_conserva_las_claves_del_gate() -> None:
    offline = run_offline_suite()

    report = build_report(offline, [_live_result()])

    assert report["schema"] == "nexo.eval_harness/1.1"
    assert {"summary", "metrics", "cases", "live"} <= set(report)
    live = report["live"]
    assert live["summary"] == {"total": 1, "executed": 1, "pass": 1, "fail": 0, "skip": 0}
    assert (live["model"], live["fixture_revision"]) == ("qwen2.5:7b", "abc123def456")
    assert live["metrics"]["objective_success_rate"] == 1.0
    assert (live["metrics"]["prompt_tokens"], live["metrics"]["output_tokens"], live["metrics"]["latency_ms"]) == (
        300,
        100,
        2000,
    )
    assert live["metrics"]["hints"] == {"syntax_alert": 1, "impact": 2}
    assert (
        report["metrics"]["tokens"] == 400 and report["metrics"]["latency_ms"] == 2000
    )  # costes live en las claves antiguas
    assert report["summary"]["offline_total"] == 14 and report["summary"]["live_pass"] == 1
    json.dumps(report)


def test_un_live_que_falla_o_se_salta_no_toca_el_plano_de_control_ni_el_gate() -> None:
    offline = run_offline_suite()
    base = build_report(offline, [])

    malo = build_report(offline, [_live_result("fail", false_completion=1, objective_success=0)])
    saltado = build_report(offline, [EvalCaseResult("live_seeded_bug", "live", "skip", "Ollama no responde")])

    for report in (malo, saltado):
        assert report["summary"]["offline_fail"] == 0
        assert report["metrics"]["false_completion_detected"] == base["metrics"]["false_completion_detected"] == 0
        assert report["metrics"]["objective_success_rate"] == base["metrics"]["objective_success_rate"]
    assert malo["live"]["metrics"]["false_completion_detected"] == 1 and malo["summary"]["live_fail"] == 1
    assert saltado["live"]["summary"]["executed"] == 0 and saltado["live"]["metrics"]["latency_ms"] is None
    assert saltado["live"]["skip_reasons"] == ["Ollama no responde"]
    assert saltado["metrics"]["tokens"] is None and saltado["metrics"]["latency_ms"] is None


def test_el_gate_de_ci_no_exige_live() -> None:
    from scripts.check_eval_gate import main as gate_main

    assert gate_main() == 0  # el gate solo mira offline: sin Ollama, sin modelo, sin --live


def test_main_con_live_y_sin_proveedor_sale_en_cero_y_lo_dice(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "benchmarks.live_cases.probe_ollama",
        lambda **kwargs: ProviderProbe(False, "Ollama no responde en http://x: OSError"),
    )

    code = main(["--live"])

    out, err = capsys.readouterr()
    assert code == 0  # el exit code sigue siendo el del plano de control
    assert json.loads(out)["live"]["skip_reasons"] == ["Ollama no responde en http://x: OSError"]
    assert "[live] live_seeded_bug: skip - Ollama no responde en http://x: OSError" in err


# ───────────────────────── corrida REAL (opt-in) ─────────────────────────


@pytest.mark.skipif(os.environ.get("NEXO_RUN_LIVE_EVAL") != "1", reason="corrida con modelo real: NEXO_RUN_LIVE_EVAL=1")
def test_corrida_real_con_ollama_local_produce_un_resultado_medido() -> None:
    results = run_live_cases(True)

    assert len(results) == 1
    result = results[0]
    if result.status == "skip":
        pytest.skip(result.reason)
    assert result.status in {"pass", "fail"}
    assert result.metrics["model"] and result.metrics["fixture_revision"] == fixture_revision()
    assert isinstance(result.metrics["latency_ms"], int)
