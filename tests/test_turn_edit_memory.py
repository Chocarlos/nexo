"""Plus 2 (2c): estado acotado del ultimo archivo escrito, firma de fallo y heuristica de atribucion."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from nexo.operational_memory import OperationalMemory
from nexo.turn_edit_memory import (
    ENV_SWITCH,
    TurnEditTracker,
    enabled,
    failure_signature,
    is_test_path,
    record_test_outcome,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ───────────────────────── interruptor ─────────────────────────


def test_esta_activo_por_defecto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_SWITCH, raising=False)

    assert enabled() is True


@pytest.mark.parametrize("valor", ["0", "false", "FALSE", "no", "off", " off "])
def test_se_apaga_con_los_valores_habituales(monkeypatch: pytest.MonkeyPatch, valor: str) -> None:
    monkeypatch.setenv(ENV_SWITCH, valor)

    assert enabled() is False


@pytest.mark.parametrize("valor", ["1", "true", "yes", "", "cualquier-cosa"])
def test_otros_valores_lo_dejan_activo(monkeypatch: pytest.MonkeyPatch, valor: str) -> None:
    monkeypatch.setenv(ENV_SWITCH, valor)

    assert enabled() is True


# ───────────────────────── firma del fallo ─────────────────────────


def test_la_firma_prefiere_el_resumen_corto_de_pytest() -> None:
    salida = "E   assert 1 == 2\nFAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed in 0.1s"

    assert failure_signature(salida) == "tests/test_a.py::test_x - assert 1 == 2"


def test_la_firma_cae_al_detalle_de_pytest_y_luego_a_unittest() -> None:
    assert failure_signature("....\nE   KeyError: 'x'\n") == "KeyError: 'x'"
    assert failure_signature("FAIL: test_x (mod.Caso.test_x)\nTraceback") == "test_x (mod.Caso.test_x)"
    assert failure_signature("ERROR: test_y (mod.Caso.test_y)") == "test_y (mod.Caso.test_y)"


def test_la_firma_sin_patron_usa_la_ultima_linea_y_se_acota() -> None:
    assert failure_signature("algo raro\n\n  Ran 3 tests  \n") == "Ran 3 tests"
    assert failure_signature("") == "pruebas fallidas"
    assert len(failure_signature("FAILED " + "x" * 500)) == 240


def test_la_firma_colapsa_espacios_y_saltos() -> None:
    assert failure_signature("FAILED  tests/t.py::a   -   boom\n") == "tests/t.py::a - boom"


# ───────────────────────── rutas de test ─────────────────────────


@pytest.mark.parametrize(
    "ruta",
    [
        "tests/test_a.py",
        "pkg/tests/helpers.py",
        "pkg/test_a.py",
        "pkg/a_test.py",
        "src/App.test.tsx",
        "src/app.spec.ts",
        "desktop\\src\\x.test.ts",
        "pkg/__tests__/a.js",
    ],
)
def test_reconoce_rutas_de_test(ruta: str) -> None:
    assert is_test_path(ruta) is True


@pytest.mark.parametrize("ruta", ["pkg/a.py", "nexo/tools.py", "src/App.tsx", "pkg/latest.py", "docs/contest.md"])
def test_no_confunde_codigo_con_tests(ruta: str) -> None:
    assert is_test_path(ruta) is False


# ───────────────────────── TurnEditTracker ─────────────────────────


def test_sin_escritura_previa_un_fallo_no_se_atribuye() -> None:
    tracker = TurnEditTracker()

    assert tracker.failed_path("c1", "firma") == ""


def test_el_fallo_se_atribuye_a_la_ultima_escritura_y_no_se_cuenta_dos_veces() -> None:
    tracker = TurnEditTracker()
    tracker.note_write("c1", "pkg/a.py")
    tracker.note_write("c1", "pkg/b.py")

    assert tracker.failed_path("c1", "firma") == "pkg/b.py"
    assert tracker.failed_path("c1", "firma") == ""  # mismo fallo, misma escritura
    assert tracker.failed_path("c1", "otra firma") == "pkg/b.py"


def test_los_intentos_cuentan_las_escrituras_desde_el_fallo() -> None:
    tracker = TurnEditTracker()
    tracker.note_write("c1", "pkg/a.py")
    tracker.failed_path("c1", "firma")
    tracker.note_write("c1", "pkg/a.py")
    tracker.note_write("c1", "pkg/a.py")

    assert tracker.passed("c1") == [("pkg/a.py", 3)]
    assert tracker.passed("c1") == []  # el ciclo se reinicia


def test_un_verde_reinicia_la_atribucion() -> None:
    tracker = TurnEditTracker()
    tracker.note_write("c1", "pkg/a.py")
    tracker.passed("c1")

    assert tracker.failed_path("c1", "firma") == ""


def test_una_escritura_vieja_ya_no_explica_un_fallo() -> None:
    clock = _Clock()
    tracker = TurnEditTracker(clock=clock)
    tracker.note_write("c1", "pkg/a.py")
    clock.now += 901

    assert tracker.failed_path("c1", "firma") == ""

    tracker.note_write("c1", "pkg/a.py")
    clock.now += 899

    assert tracker.failed_path("c1", "firma") == "pkg/a.py"


def test_las_conversaciones_estan_aisladas_y_acotadas() -> None:
    tracker = TurnEditTracker()
    tracker.note_write("c1", "pkg/a.py")

    assert tracker.failed_path("c2", "firma") == ""
    for indice in range(40):
        tracker.note_write(f"conv-{indice}", "pkg/x.py")

    assert tracker.failed_path("c1", "firma") == ""  # la mas antigua se descarto
    assert tracker.failed_path("conv-39", "firma") == "pkg/x.py"


def test_las_rutas_pendientes_estan_acotadas() -> None:
    tracker = TurnEditTracker()
    atribuidas = []
    for indice in range(20):
        tracker.note_write("c1", f"pkg/m{indice}.py")
        atribuidas.append(tracker.failed_path("c1", "firma"))

    assert sum(1 for ruta in atribuidas if ruta) == 8


def test_acceso_concurrente_no_corrompe_el_estado() -> None:
    tracker = TurnEditTracker()

    def trabajar(indice: int) -> None:
        for vuelta in range(200):
            tracker.note_write(f"c{indice % 3}", f"pkg/m{vuelta % 5}.py")
            tracker.failed_path(f"c{indice % 3}", f"firma{vuelta % 4}")
            tracker.passed(f"c{indice % 3}")

    hilos = [threading.Thread(target=trabajar, args=(indice,)) for indice in range(8)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(30)

    assert not any(hilo.is_alive() for hilo in hilos)


# ───────────────────────── record_test_outcome ─────────────────────────


def _memory(tmp_path: Path) -> OperationalMemory:
    return OperationalMemory(tmp_path / "operational_memory.json")


def test_record_test_outcome_registra_fallo_y_luego_reparacion(tmp_path: Path) -> None:
    memory, tracker = _memory(tmp_path), TurnEditTracker()
    tracker.note_write("c1", "pkg/a.py")

    record_test_outcome(
        memory,
        tracker,
        "c1",
        status="failed",
        returncode=1,
        output="FAILED tests/test_a.py::t - boom",
        skipped=False,
    )
    record_test_outcome(memory, tracker, "c1", status="ok", returncode=0, output="1 passed", skipped=False)

    snapshot = memory.snapshot()
    assert [(p.module_path, p.error_signature, p.source) for p in snapshot.failure_patterns] == [
        ("pkg/a.py", "tests/test_a.py::t - boom", "turn_loop")
    ]
    assert [(p.module_path, p.change_type, p.tests_passed, p.attempts) for p in snapshot.repair_patterns] == [
        ("pkg/a.py", "turn_edit", True, 1)
    ]


def test_record_test_outcome_redacta_secretos_de_la_salida(tmp_path: Path) -> None:
    memory, tracker = _memory(tmp_path), TurnEditTracker()
    tracker.note_write("c1", "pkg/a.py")

    record_test_outcome(
        memory,
        tracker,
        "c1",
        status="failed",
        returncode=1,
        output="FAILED tests/t.py::x - token sk-secreto-1234567890abcdef filtrado",
        skipped=False,
    )

    assert "sk-secreto-1234567890abcdef" not in memory.file_path.read_text(encoding="utf-8")
