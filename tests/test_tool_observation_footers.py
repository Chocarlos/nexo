"""Plus 1 y Plus 2: pies de impacto (grafo) y de memoria operativa, y la memoria desde el chat (2c).

Los pies solo llegan con fuentes de agente; ``/read-file``, HTTP y MCP quedan limpios.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig, ImpactReport, RiskLevel
from nexo.filesystem_scope import FilesystemLocation
from nexo.inventory import ProjectInventory
from nexo.operational_memory import OperationalMemory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner
from nexo.tool_observation_hints import apply_observation_hints, impact_footer, operational_memory_footer
from nexo.tools import AgentToolRegistry, ToolResult
from nexo.turn_edit_memory import ENV_SWITCH, TurnEditTracker
from tests.test_code_graph import _make_mini_repo


def _report(
    dependents: list[str] | None = None,
    tests: list[str] | None = None,
    *,
    risk: RiskLevel = RiskLevel.MEDIUM,
    truncated: bool = False,
) -> ImpactReport:
    return ImpactReport(
        changed_paths=["pkg/a.py"],
        direct_dependents=list(dependents or []),
        transitive_risk=[],
        affected_tests=list(tests or []),
        risk_level=risk,
        recommendation="",
        truncated=truncated,
    )


class _FakeGraph:
    def __init__(self, report: ImpactReport | None = None, *, error: Exception | None = None) -> None:
        self.report = report
        self.error = error
        self.calls: list[str] = []

    def try_impact_surface(self, path: str) -> ImpactReport | None:
        self.calls.append(path)
        if self.error is not None:
            raise self.error
        return self.report


def _memory(tmp_path: Path) -> OperationalMemory:
    return OperationalMemory(tmp_path / "data" / "operational_memory.json")


# ───────────────────────── impact_footer ─────────────────────────


def test_pie_de_lectura_cuenta_dependientes_y_lista_tests() -> None:
    graph = _FakeGraph(_report(["pkg/b.py", "pkg/c.py"], ["tests/test_a.py"]))

    footer = impact_footer(graph, "pkg/a.py")

    assert footer == (
        "[Impacto (grafo)] 2 dependientes directos: pkg/b.py, pkg/c.py | tests: tests/test_a.py | riesgo MEDIUM"
    )
    assert graph.calls == ["pkg/a.py"]


def test_pie_de_lectura_con_un_solo_dependiente_va_en_singular() -> None:
    footer = impact_footer(_FakeGraph(_report(["pkg/b.py"], ["tests/test_a.py"], risk=RiskLevel.HIGH)), "pkg/a.py")

    assert footer.startswith("[Impacto (grafo)] 1 dependiente directo: pkg/b.py")
    assert footer.endswith("riesgo HIGH")


def test_pie_de_escritura_se_orienta_a_la_accion() -> None:
    footer = impact_footer(_FakeGraph(_report(["pkg/b.py"], ["tests/test_a.py"])), "pkg/a.py", for_write=True)

    assert footer == (
        "[Impacto (grafo)] revisa los dependientes: pkg/b.py"
        " | tests sugeridos para run_tests: tests/test_a.py | riesgo MEDIUM"
    )


def test_las_listas_se_recortan_a_cinco_con_el_resto_contado() -> None:
    dependents = [f"pkg/m{i}.py" for i in range(8)]
    tests = [f"tests/test_m{i}.py" for i in range(7)]

    footer = impact_footer(_FakeGraph(_report(dependents, tests)), "pkg/a.py")

    assert "pkg/m4.py (+3)" in footer
    assert "pkg/m5.py" not in footer
    assert "tests/test_m4.py (+2)" in footer
    assert footer.startswith("[Impacto (grafo)] 8 dependientes directos")


def test_un_test_que_importa_el_modulo_cuenta_como_test_no_como_dependiente() -> None:
    footer = impact_footer(_FakeGraph(_report(["pkg/b.py", "tests/test_b.py"], [])), "pkg/a.py")

    assert footer == "[Impacto (grafo)] 1 dependiente directo: pkg/b.py | tests: tests/test_b.py | riesgo MEDIUM"


def test_sin_tests_asociados_o_sin_dependientes_lo_dice() -> None:
    sin_tests = impact_footer(_FakeGraph(_report(["pkg/b.py"], [])), "pkg/a.py")
    sin_dependientes = impact_footer(_FakeGraph(_report([], ["tests/test_a.py"], risk=RiskLevel.LOW)), "pkg/a.py")

    assert "| sin tests asociados |" in sin_tests
    assert sin_dependientes == "[Impacto (grafo)] sin dependientes directos | tests: tests/test_a.py | riesgo LOW"


@pytest.mark.parametrize(
    "graph",
    [
        None,
        _FakeGraph(None),
        _FakeGraph(_report(["pkg/b.py"], truncated=True)),
        _FakeGraph(_report([], [])),
        _FakeGraph(error=RuntimeError("boom")),
    ],
    ids=["sin-grafo", "no-listo-o-sin-modulo", "truncado", "sin-nada-que-decir", "falla"],
)
def test_el_pie_de_impacto_se_omite(graph: object) -> None:
    assert impact_footer(graph, "pkg/a.py") == ""  # type: ignore[arg-type]


# ───────────────────────── try_impact_surface con grafo real ─────────────────────────


def _real_graph(root: Path) -> CodeKnowledgeGraph:
    inventory = _make_mini_repo(root)
    graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inventory)
    graph.build_from_inventory()
    return graph


def test_pie_con_el_grafo_real(tmp_path: Path) -> None:
    graph = _real_graph(tmp_path)

    footer = impact_footer(graph, "pkg/a.py")

    assert footer.startswith("[Impacto (grafo)]")
    assert "pkg/b.py" in footer


def test_try_impact_surface_devuelve_none_sin_grafo_listo_o_sin_modulo(tmp_path: Path) -> None:
    inventory = _make_mini_repo(tmp_path)
    sin_construir = CodeKnowledgeGraph(
        backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inventory
    )

    assert sin_construir.try_impact_surface("pkg/a.py") is None
    assert _real_graph(tmp_path).try_impact_surface("pkg/no_existe.py") is None


def test_try_impact_surface_no_espera_el_lock_de_un_build(tmp_path: Path) -> None:
    graph = _real_graph(tmp_path)
    tomado, soltar = threading.Event(), threading.Event()

    def sostener() -> None:
        with graph._lock:
            tomado.set()
            soltar.wait(10)

    hilo = threading.Thread(target=sostener, daemon=True)
    hilo.start()
    assert tomado.wait(10)
    try:
        assert graph.try_impact_surface("pkg/b.py") is None
    finally:
        soltar.set()
        hilo.join(10)

    assert graph.try_impact_surface("pkg/b.py") is not None


def test_try_impact_surface_con_el_grafo_truncado_no_opina(tmp_path: Path) -> None:
    graph = _real_graph(tmp_path)
    graph._truncated = True

    assert graph.try_impact_surface("pkg/b.py") is None


# ───────────────────────── operational_memory_footer ─────────────────────────


def test_sin_memoria_o_sin_datos_del_archivo_no_hay_pie(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/otro.py", error_signature="AssertionError: otro")

    assert operational_memory_footer(None, "pkg/a.py") == ""
    assert operational_memory_footer(memory, "pkg/a.py") == ""


def test_un_fallo_previo_se_muestra_con_su_frecuencia(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="AssertionError: assert 1 == 2")

    assert operational_memory_footer(memory, "pkg/a.py") == (
        "[Memoria del archivo] fallos previos conocidos:\n  - AssertionError: assert 1 == 2 (1x)"
    )


def test_el_fallo_repetido_se_marca_estable_y_se_ordena_por_frecuencia(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="raro")
    for _ in range(3):
        memory.record_failure(module_path="pkg/a.py", error_signature="frecuente")
    memory.record_failure(module_path="pkg/a.py", error_signature="tercero")

    lineas = operational_memory_footer(memory, "pkg/a.py").splitlines()

    assert lineas[1] == "  - frecuente (3x, estable)"
    assert len(lineas) == 3  # cabecera + como maximo dos fallos


def test_el_arreglo_que_funciono_sale_del_repair_pattern(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="AssertionError")
    memory.record_repair(module_path="pkg/a.py", change_type="turn_edit", tests_passed=True, attempts=2)
    memory.record_repair(module_path="pkg/a.py", change_type="patch_retry", tests_passed=False, attempts=1)

    footer = operational_memory_footer(memory, "pkg/a.py")

    assert footer.splitlines()[-1] == "  arreglo que funciono: turn_edit, 2 intento(s), tests verdes"
    assert "patch_retry" not in footer


def test_solo_reparacion_tambien_da_pie(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_repair(module_path="pkg/a.py", change_type="turn_edit", tests_passed=True, attempts=1)

    assert operational_memory_footer(memory, "pkg/a.py") == (
        "[Memoria del archivo]\n  arreglo que funciono: turn_edit, 1 intento(s), tests verdes"
    )


def test_la_ruta_se_normaliza_como_la_memoria(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg\\a.py", error_signature="AssertionError")

    assert "AssertionError" in operational_memory_footer(memory, "/pkg/a.py")


def test_el_texto_se_recorta_a_200_caracteres_y_muestra_el_arreglo_si_existe(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(
        module_path="pkg/a.py", error_signature="x" * 300, successful_fix_summary="Normalizar la entrada antes"
    )

    linea = operational_memory_footer(memory, "pkg/a.py").splitlines()[1]

    assert linea.startswith("  - " + "x" * 200 + " (1x)")
    assert "x" * 201 not in linea
    assert linea.endswith("-> arreglo: Normalizar la entrada antes")


def test_los_patrones_vencidos_no_salen(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="viejo")
    payload = json.loads(memory.file_path.read_text(encoding="utf-8"))
    payload["failure_patterns"][0]["last_seen"] = "2020-01-01T00:00:00Z"
    memory.file_path.write_text(json.dumps(payload), encoding="utf-8")

    assert operational_memory_footer(memory, "pkg/a.py") == ""


def test_una_memoria_rota_no_tumba_el_pie() -> None:
    class _Rota:
        def snapshot(self) -> object:
            raise OSError("disco")

    assert operational_memory_footer(_Rota(), "pkg/a.py") == ""  # type: ignore[arg-type]


# ───────────────────────── gancho: pies en lecturas y escrituras ─────────────────────────


def _fake_registry(
    root: Path,
    *,
    graph: object | None = None,
    memory: OperationalMemory | None = None,
    tracker: TurnEditTracker | None = None,
    scope: object | None = None,
) -> SimpleNamespace:
    resolved = SimpleNamespace(location=FilesystemLocation.PROJECT, authorization_root=root)
    return SimpleNamespace(
        project_context=SimpleNamespace(profile=SimpleNamespace(root_path=root)),
        filesystem_scope_resolver=SimpleNamespace(resolve=lambda _path: resolved, conversation_scope=scope),
        code_graph=graph,
        operational_memory=memory,
        turn_edit_tracker=tracker if tracker is not None else TurnEditTracker(),
    )


def _read_result(root: Path, rel: str = "pkg/a.py") -> ToolResult:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("VALOR = 1\n", encoding="utf-8")
    return ToolResult("read_file", "ok", "VALOR = 1\n", {"path": rel, "absolute_path": str(path)})


def _write_result(root: Path, rel: str, content: str = "x = 1\n", name: str = "write_file") -> ToolResult:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return ToolResult(name, "ok", "Archivo editado.", {"path": str(path)})


def test_la_lectura_lleva_los_dos_pies_con_fuente_de_agente(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="AssertionError")
    registry = _fake_registry(tmp_path, graph=_FakeGraph(_report(["pkg/b.py"], ["tests/test_a.py"])), memory=memory)
    original = _read_result(tmp_path)

    result = apply_observation_hints(registry, "read_file", {"path": "pkg/a.py"}, original, "turn_tool_loop")

    lineas = result.output.splitlines()
    assert lineas[0] == "VALOR = 1"
    assert lineas[1].startswith("[Impacto (grafo)] 1 dependiente directo: pkg/b.py")
    assert lineas[2] == "[Memoria del archivo] fallos previos conocidos:"
    assert len(result.artifacts["observation_footers"]) == 2
    assert result.artifacts["path"] == "pkg/a.py"


@pytest.mark.parametrize("source", ["http", "mcp", "composer", "remote", "mission_controller", "runtime_job", ""])
def test_los_pies_no_llegan_a_superficies_que_no_son_de_agente(tmp_path: Path, source: str) -> None:
    registry = _fake_registry(tmp_path, graph=_FakeGraph(_report(["pkg/b.py"])), memory=_memory(tmp_path))
    original = _read_result(tmp_path)

    assert apply_observation_hints(registry, "read_file", {"path": "pkg/a.py"}, original, source) is original


def test_una_ventana_que_no_empieza_en_la_linea_1_no_repite_el_pie(tmp_path: Path) -> None:
    graph = _FakeGraph(_report(["pkg/b.py"]))
    registry = _fake_registry(tmp_path, graph=graph)
    original = _read_result(tmp_path)

    intermedia = apply_observation_hints(
        registry, "read_file", {"path": "pkg/a.py", "start_line": 40, "end_line": 80}, original, "turn_tool_loop"
    )
    desde_el_inicio = apply_observation_hints(
        registry, "read_file", {"path": "pkg/a.py", "start_line": 1, "end_line": 80}, original, "turn_tool_loop"
    )

    assert intermedia is original
    assert "[Impacto (grafo)]" in desde_el_inicio.output
    assert graph.calls == ["pkg/a.py"]  # la ventana intermedia ni siquiera consulta el grafo


def test_un_archivo_fuera_del_proyecto_no_lleva_pies(tmp_path: Path) -> None:
    root = tmp_path / "proyecto"
    root.mkdir()
    graph = _FakeGraph(_report(["pkg/b.py"]))
    registry = _fake_registry(root, graph=graph)
    fuera = tmp_path / "otro" / "a.py"
    fuera.parent.mkdir()
    fuera.write_text("x = 1\n", encoding="utf-8")
    original = ToolResult("read_file", "ok", "x = 1\n", {"path": str(fuera), "absolute_path": str(fuera)})

    assert apply_observation_hints(registry, "read_file", {"path": str(fuera)}, original, "turn_tool_loop") is original
    assert graph.calls == []


def test_la_escritura_lleva_alerta_primero_y_pies_orientados_a_la_accion(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="AssertionError")
    registry = _fake_registry(tmp_path, graph=_FakeGraph(_report(["pkg/b.py"], ["tests/test_a.py"])), memory=memory)
    original = _write_result(tmp_path, "pkg/a.py", "def roto(:\n")

    result = apply_observation_hints(registry, "write_file", {"path": "pkg/a.py"}, original, "turn_tool_loop")

    lineas = result.output.splitlines()
    assert lineas[0] == "Archivo editado."
    assert lineas[1].startswith("[Alerta AST] pkg/a.py:1")
    assert any(linea.startswith("[Impacto (grafo)] revisa los dependientes: pkg/b.py") for linea in lineas)
    assert any(linea == "[Memoria del archivo] fallos previos conocidos:" for linea in lineas)
    assert set(result.artifacts) >= {"post_write_diagnostics", "observation_footers"}


def test_una_escritura_valida_sin_nada_que_decir_devuelve_el_mismo_resultado(tmp_path: Path) -> None:
    registry = _fake_registry(tmp_path, graph=_FakeGraph(_report([], [])), memory=_memory(tmp_path))
    original = _write_result(tmp_path, "pkg/a.py")

    assert apply_observation_hints(registry, "write_file", {"path": "pkg/a.py"}, original, "turn_tool_loop") is original


# ───────────────────────── 2c: la memoria se alimenta desde el chat ─────────────────────────


def _tests_result(status: str, returncode: int, output: str = "", **artifacts: object) -> ToolResult:
    return ToolResult(
        "run_tests",
        status,
        output,
        {"returncode": returncode, **artifacts},
        blocked_reason="tests_failed" if status == "failed" else "",
    )


_FAILED_OUTPUT = (
    "Comando: python -m pytest\n\nCodigo de salida: 1\n\nSalida:\n"
    "E   AssertionError: assert 1 == 2\n"
    "FAILED tests/test_a.py::test_valor - AssertionError: assert 1 == 2\n"
)


def _run(registry: SimpleNamespace, name: str, result: ToolResult, source: str = "turn_tool_loop") -> ToolResult:
    return apply_observation_hints(registry, name, {"path": "pkg/a.py"}, result, source)


def test_ciclo_completo_escribir_fallar_y_reparar_alimenta_la_memoria(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    fallo = _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))
    snapshot = memory.snapshot()

    assert fallo.output == _FAILED_OUTPUT  # run_tests no se toca
    assert [(p.module_path, p.frequency, p.source) for p in snapshot.failure_patterns] == [("pkg/a.py", 1, "turn_loop")]
    assert snapshot.failure_patterns[0].error_signature == "tests/test_a.py::test_valor - AssertionError: assert 1 == 2"
    assert snapshot.failure_patterns[0].stable is False  # una sesion no basta para "estable"

    _run(registry, "apply_file_diff", _write_result(tmp_path, "pkg/a.py", name="apply_file_diff"))
    _run(registry, "run_tests", _tests_result("ok", 0, "2 passed"))
    reparaciones = memory.snapshot().repair_patterns

    assert [(p.module_path, p.change_type, p.attempts, p.tests_passed, p.source) for p in reparaciones] == [
        ("pkg/a.py", "turn_edit", 2, True, "turn_loop")
    ]


def test_el_mismo_fallo_repetido_sin_cambios_no_infla_la_frecuencia(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    for _ in range(3):
        _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))

    assert [p.frequency for p in memory.snapshot().failure_patterns] == [1]


def test_un_fallo_distinto_del_mismo_archivo_si_se_registra(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))
    _run(registry, "run_tests", _tests_result("failed", 1, "FAILED tests/test_a.py::test_otro - KeyError: 'x'\n"))

    assert len(memory.snapshot().failure_patterns) == 2


def test_tests_en_verde_sin_fallo_previo_no_registran_nada(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(registry, "run_tests", _tests_result("ok", 0, "2 passed"))

    snapshot = memory.snapshot()
    assert snapshot.failure_patterns == () and snapshot.repair_patterns == ()


def test_tras_un_verde_un_fallo_posterior_ya_no_se_atribuye_a_la_escritura_vieja(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(registry, "run_tests", _tests_result("ok", 0, "2 passed"))
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))

    assert memory.snapshot().failure_patterns == ()


@pytest.mark.parametrize(
    ("result", "motivo"),
    [
        (_tests_result("failed", 5, "no tests ran"), "pytest 5: nada que correr"),
        (_tests_result("failed", 2, "interrupted"), "pytest 2: interrumpido"),
        (_tests_result("ok", 0, "no hay tests", skipped=True), "sin carpeta tests/"),
        (_tests_result("blocked", 1, "exige aprobacion"), "bloqueado, no corrio"),
    ],
    ids=["codigo-5", "codigo-2", "omitido", "bloqueado"],
)
def test_solo_un_fallo_real_de_pruebas_cuenta(tmp_path: Path, result: ToolResult, motivo: str) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(registry, "run_tests", result)

    snapshot = memory.snapshot()
    assert snapshot.failure_patterns == () and snapshot.repair_patterns == (), motivo


def test_escribir_un_test_no_atribuye_el_fallo_a_ese_test(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "tests/test_a.py"))
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))

    assert memory.snapshot().failure_patterns == ()


def test_una_escritura_fuera_del_proyecto_no_se_anota(tmp_path: Path) -> None:
    root = tmp_path / "proyecto"
    root.mkdir()
    memory = _memory(tmp_path)
    registry = _fake_registry(root, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path / "otro", "a.py"))
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))

    assert memory.snapshot().failure_patterns == ()


@pytest.mark.parametrize("source", ["agent_runtime", "http", "composer", "mission_controller"])
def test_solo_el_chat_y_los_subagentes_alimentan_la_memoria(tmp_path: Path, source: str) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"), source)
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT), source)

    assert memory.snapshot().failure_patterns == ()


def test_el_subagente_tambien_alimenta_la_memoria(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"), "subagent")
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT), "subagent")

    assert len(memory.snapshot().failure_patterns) == 1


@pytest.mark.parametrize("valor", ["0", "false", "no", "off", "OFF"])
def test_el_interruptor_apagado_no_escribe_nada(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, valor: str) -> None:
    monkeypatch.setenv(ENV_SWITCH, valor)
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))
    _run(registry, "run_tests", _tests_result("ok", 0, "ok"))

    assert not memory.file_path.exists()


def test_sin_memoria_operativa_el_gancho_no_hace_nada(tmp_path: Path) -> None:
    registry = _fake_registry(tmp_path, memory=None)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    resultado = _tests_result("failed", 1, _FAILED_OUTPUT)

    assert _run(registry, "run_tests", resultado) is resultado


def test_las_conversaciones_no_comparten_el_ultimo_archivo(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    tracker = TurnEditTracker()
    una = _fake_registry(tmp_path, memory=memory, tracker=tracker, scope=SimpleNamespace(conversation_id="c1"))
    otra = _fake_registry(tmp_path, memory=memory, tracker=tracker, scope=SimpleNamespace(conversation_id="c2"))

    _run(una, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(otra, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))

    assert memory.snapshot().failure_patterns == ()


def test_el_footer_de_un_fallo_registrado_en_el_chat_aparece_en_la_siguiente_lectura(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    registry = _fake_registry(tmp_path, memory=memory)

    _run(registry, "write_file", _write_result(tmp_path, "pkg/a.py"))
    _run(registry, "run_tests", _tests_result("failed", 1, _FAILED_OUTPUT))
    leido = _run(registry, "read_file", _read_result(tmp_path))

    assert "[Memoria del archivo] fallos previos conocidos:" in leido.output
    assert "test_valor - AssertionError: assert 1 == 2 (1x)" in leido.output


# ───────────────────────── registry real ─────────────────────────


def _real_registry(root: Path, *, graph: CodeKnowledgeGraph | None, memory: OperationalMemory) -> AgentToolRegistry:
    context = ProjectContextManager(root, ".chatbot_data")
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=2000)
    inventory.refresh()
    return AgentToolRegistry(
        project_context=context,
        inventory=inventory,
        patcher=RepoPatcher(context),
        shell_runner=SafeShellRunner(project_root=context.profile.root_path, timeout_seconds=10),
        code_graph=graph,
        operational_memory=memory,
    )


def test_registry_real_pone_los_pies_solo_con_fuente_de_agente(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="AssertionError: assert 1 == 2")
    graph = _real_graph(tmp_path)
    registry = _real_registry(tmp_path, graph=graph, memory=memory)

    agente = registry.execute("read_file", path="pkg/a.py", _source="turn_tool_loop")
    composer = registry.execute("read_file", path="pkg/a.py", _source="composer")
    http = registry.execute("read_file", path="pkg/a.py", _source="http")

    assert agente.ok and "[Impacto (grafo)]" in agente.output and "[Memoria del archivo]" in agente.output
    assert agente.output.startswith('"""Modulo a."""')
    for limpia in (composer, http):
        assert limpia.ok
        assert "[Impacto (grafo)]" not in limpia.output and "[Memoria del archivo]" not in limpia.output
    # El cuerpo de la lectura es identico: los pies solo se anaden al final.
    assert composer.output == http.output
    assert agente.output.startswith(composer.output)
    assert len(agente.output) > len(composer.output)


# ───────────────────────── evento observation_hint ─────────────────────────


class _Bus:
    def __init__(self) -> None:
        self.events: list[object] = []

    def emit(self, event: object) -> None:
        self.events.append(event)


def _announced(bus: _Bus) -> list[tuple[str, list[str]]]:
    return [(e.payload["tool_name"], e.payload["kinds"]) for e in bus.events]  # type: ignore[attr-defined]


def test_cada_pista_dada_al_modelo_se_anuncia_por_clase_sin_su_texto(tmp_path: Path) -> None:
    memory = _memory(tmp_path)
    memory.record_failure(module_path="pkg/a.py", error_signature="AssertionError: secreto-que-no-debe-salir")
    registry = _fake_registry(tmp_path, graph=_FakeGraph(_report(["pkg/b.py"], ["tests/test_a.py"])), memory=memory)
    registry.event_bus = bus = _Bus()

    apply_observation_hints(
        registry,
        "write_file",
        {"path": "pkg/a.py"},
        _write_result(tmp_path, "pkg/a.py", "def roto(:\n"),
        "turn_tool_loop",
    )
    apply_observation_hints(registry, "read_file", {"path": "pkg/a.py"}, _read_result(tmp_path), "turn_tool_loop")

    assert _announced(bus) == [
        ("write_file", ["syntax_alert", "impact", "memory"]),
        ("read_file", ["impact", "memory"]),
    ]
    assert "secreto-que-no-debe-salir" not in str([event.payload for event in bus.events])  # type: ignore[attr-defined]
    assert {event.event_type for event in bus.events} == {"observation_hint"}  # type: ignore[attr-defined]


def test_un_import_local_inexistente_se_anuncia_como_import_alert(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    registry = _fake_registry(tmp_path)
    registry.event_bus = bus = _Bus()

    apply_observation_hints(
        registry,
        "write_file",
        {"path": "pkg/uso.py"},
        _write_result(tmp_path, "pkg/uso.py", "from pkg.nada import x\n"),
        "turn_tool_loop",
    )

    assert _announced(bus) == [("write_file", ["import_alert"])]


def test_sin_pistas_o_sin_bus_no_hay_evento_ni_fallo(tmp_path: Path) -> None:
    registry = _fake_registry(tmp_path)
    registry.event_bus = bus = _Bus()

    apply_observation_hints(
        registry, "write_file", {"path": "pkg/a.py"}, _write_result(tmp_path, "pkg/a.py"), "turn_tool_loop"
    )
    sin_bus = _fake_registry(tmp_path)
    resultado = apply_observation_hints(
        sin_bus,
        "write_file",
        {"path": "pkg/a.py"},
        _write_result(tmp_path, "pkg/b.py", "def roto(:\n"),
        "turn_tool_loop",
    )

    assert bus.events == []
    assert "[Alerta AST]" in resultado.output  # sin bus la pista se da igual


def test_un_bus_roto_no_tumba_la_pista(tmp_path: Path) -> None:
    class Roto:
        def emit(self, event: object) -> None:
            raise RuntimeError("bus caido")

    registry = _fake_registry(tmp_path)
    registry.event_bus = Roto()

    resultado = apply_observation_hints(
        registry,
        "write_file",
        {"path": "pkg/a.py"},
        _write_result(tmp_path, "pkg/a.py", "def roto(:\n"),
        "turn_tool_loop",
    )

    assert "[Alerta AST]" in resultado.output
