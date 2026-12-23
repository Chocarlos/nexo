"""Phased test runner for Nexo.

Phases (definitions live in nexo/test_strategy.py):

- phase1: fast validation — bytecode clean, syntax check, optional lint and
  type-check (explicit SKIP when the tool is not installed), plus the
  security/contract-critical unit tests.
- phase2: integration, runtime and component tests.
- full:   close-out gate: compileall, Ruff, mypy, global Pyright baseline,
  architecture ratchet, pytest with branch coverage, critical coverage gate,
  package build and whitespace diff check.
  Phases speed up feedback; "full" remains the close-out criterion.

Per-module timings are cached in .test_timings.json (gitignored). When the
cache exists, the non-pinned phase1 modules are rebalanced automatically so
phase1 stays under its time budget (see rebalance_phases in test_strategy.py);
security-critical modules never leave phase1. Use --no-rebalance to force the
static definitions.

Exit codes:
  0 = OK, 1 = test/lint findings, 2 = runner error.

Usage:
  python scripts/test_phases.py phase1
  python scripts/test_phases.py phase2
  python scripts/test_phases.py full
  python scripts/test_phases.py phase1 --list
  python scripts/test_phases.py phase1 --skip-static
  python scripts/test_phases.py phase1 --no-rebalance
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nexo.test_strategy import (  # noqa: E402
    PHASE1_TEST_MODULES,
    PHASE2_TEST_DISCOVER_DIRS,
    PHASE2_TEST_MODULES,
    rebalance_phases,
)
from scripts.test_clean import clean_bytecode  # noqa: E402

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2

_TIMINGS_FILE = ROOT / ".test_timings.json"
FULL_REQUIRED_MODULES = ("ruff", "mypy", "pyright", "coverage", "build")


def _module_available(name: str) -> bool:
    spec = importlib.util.find_spec(name)
    if spec is None:
        return False
    if getattr(spec, "origin", "") is None and getattr(spec, "loader", "") is None:
        # Un directorio pelado del repo (p. ej. build/ stale de un empaquetado
        # previo) satisface find_spec como namespace package sin que el modulo
        # real este instalado; python -m build fallaria despues con el criptico
        # "No module named build.__main__". Solo cuenta como instalado si alguna
        # de sus ubicaciones NO es ese directorio del repo.
        stale_dir = (ROOT / name).resolve()
        locations = [Path(loc).resolve() for loc in (spec.submodule_search_locations or []) if loc]
        if locations and all(loc == stale_dir for loc in locations):
            print(
                f"[WARN] modulo '{name}': solo se encontro el directorio stale {stale_dir}; "
                "instala el paquete real (pip install -e .[dev]) o borra ese directorio."
            )
            return False
    return True


def _missing_modules(module_names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(name for name in module_names if not _module_available(name))


def _full_preflight() -> int:
    missing = _missing_modules(FULL_REQUIRED_MODULES)
    if missing:
        print("[FAIL] full preflight: faltan modulos dev: " + ", ".join(missing))
        print("Instala el extra dev del proyecto antes del cierre: python -m pip install -e .[dev]")
        return EXIT_ERROR
    print("[PASS] full preflight: herramientas dev disponibles")
    return EXIT_OK


def _require_full_tools() -> None:
    missing = _missing_modules(FULL_REQUIRED_MODULES)
    if missing:
        raise RuntimeError("faltan modulos dev para full: " + ", ".join(missing))


def _run_step(name: str, argv: list[str]) -> tuple[str, int, float]:
    started = time.perf_counter()
    completed = subprocess.run(argv, cwd=ROOT, check=False)
    elapsed = time.perf_counter() - started
    status = "PASS" if completed.returncode == 0 else "FAIL"
    print(f"[{status}] {name} ({elapsed:.1f}s)")
    return name, completed.returncode, elapsed


def clean_packaging_build_cache() -> None:
    target = (ROOT / "build").resolve()
    root = ROOT.resolve()
    if not target.exists():
        return
    if target.name != "build" or root not in target.parents:
        raise RuntimeError(f"build cache fuera del workspace esperado: {target}")
    shutil.rmtree(target)


def _optional_tool_step(name: str, tool: str, argv: list[str]) -> tuple[str, int, float] | None:
    if importlib.util.find_spec(tool) is None:
        print(f"[SKIP] {name}: modulo '{tool}' no esta instalado (opcional)")
        return None
    return _run_step(name, argv)


# ---------------------------------------------------------------------------
# Cache de tiempos por modulo (alimenta el rebalanceo de fases)
# ---------------------------------------------------------------------------


def _load_timings() -> dict[str, float]:
    if not _TIMINGS_FILE.exists():
        return {}
    try:
        payload = json.loads(_TIMINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    timings: dict[str, float] = {}
    for name, value in payload.items():
        try:
            timings[str(name)] = float(value)
        except (TypeError, ValueError):
            continue
    return timings


def _merge_timings(new_timings: dict[str, float]) -> None:
    if not new_timings:
        return
    merged = _load_timings()
    merged.update(new_timings)
    try:
        _TIMINGS_FILE.write_text(json.dumps(merged, indent=2, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        print(f"[WARN] no se pudo guardar el cache de tiempos: {exc.__class__.__name__}")


def _effective_phases(no_rebalance: bool) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """Particion efectiva de modulos y si proviene del rebalanceo por cache."""
    if no_rebalance:
        return PHASE1_TEST_MODULES, PHASE2_TEST_MODULES, False
    timings = _load_timings()
    if not timings:
        return PHASE1_TEST_MODULES, PHASE2_TEST_MODULES, False
    phase1, phase2 = rebalance_phases(timings)
    rebalanced = phase1 != PHASE1_TEST_MODULES or phase2 != PHASE2_TEST_MODULES
    return phase1, phase2, rebalanced


def _run_modules_step(name: str, modules: tuple[str, ...]) -> tuple[str, int, float]:
    """Run test modules in one subprocess, caching per-module timings."""
    timings_tmp = ROOT / f".test_timings.{os.getpid()}.tmp.json"
    try:
        step = _run_step(
            name,
            [
                sys.executable,
                str(ROOT / "scripts" / "run_phase_modules.py"),
                "--timings-out",
                str(timings_tmp),
                *modules,
            ],
        )
        # Los tiempos son validos aunque la fase falle: se cachean igualmente.
        try:
            payload = json.loads(timings_tmp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            _merge_timings(
                {str(key): float(value) for key, value in payload.items() if isinstance(value, (int, float))}
            )
        return step
    finally:
        try:
            timings_tmp.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Fases
# ---------------------------------------------------------------------------


def _phase1(skip_static: bool, modules: tuple[str, ...]) -> list[tuple[str, int, float]]:
    removed_pyc, removed_dirs = clean_bytecode(ROOT)
    print(f"[PASS] bytecode limpio ({removed_pyc} .pyc, {removed_dirs} __pycache__)")
    results: list[tuple[str, int, float]] = []
    results.append(
        _run_step(
            "syntax-check (compileall)",
            [sys.executable, "-m", "compileall", "-q", "nexo", "scripts"],
        )
    )
    if not skip_static:
        lint = _optional_tool_step("lint (ruff)", "ruff", [sys.executable, str(ROOT / "scripts" / "lint.py")])
        if lint is not None:
            results.append(lint)
        typecheck = _optional_tool_step("type-check (mypy)", "mypy", [sys.executable, "-m", "mypy", "nexo"])
        if typecheck is not None:
            results.append(typecheck)
    results.append(_run_modules_step("unit tests criticos", modules))
    return results


def _phase2(modules: tuple[str, ...]) -> list[tuple[str, int, float]]:
    results = [_run_modules_step("runtime/component tests", modules)]
    for directory in PHASE2_TEST_DISCOVER_DIRS:
        results.append(
            _run_step(
                f"integration tests ({directory})",
                [sys.executable, "-m", "pytest", directory, "-q"],
            )
        )
    return results


def _full() -> list[tuple[str, int, float]]:
    _require_full_tools()
    removed_pyc, removed_dirs = clean_bytecode(ROOT)
    print(f"[PASS] bytecode limpio ({removed_pyc} .pyc, {removed_dirs} __pycache__)")
    clean_packaging_build_cache()
    build_dir = ROOT / ".test_tmp" / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    return [
        _run_step(
            "syntax-check (compileall)",
            [sys.executable, "-m", "compileall", "-q", "nexo", "scripts"],
        ),
        # ruff check + ruff format --check en un solo paso (scripts/lint.py).
        _run_step("lint (ruff)", [sys.executable, str(ROOT / "scripts" / "lint.py")]),
        _run_step("type-check (mypy)", [sys.executable, "-m", "mypy", "nexo"]),
        _run_step(
            "type-check (pyright global baseline)",
            [
                sys.executable,
                str(ROOT / "scripts" / "check_pyright_baseline.py"),
            ],
        ),
        _run_step(
            "architecture gate",
            [sys.executable, str(ROOT / "scripts" / "check_architecture.py")],
        ),
        _run_step(
            "suite completa con branch coverage",
            [sys.executable, "-m", "coverage", "run", "--branch", "-m", "pytest", "-q"],
        ),
        _run_step("coverage report", [sys.executable, "-m", "coverage", "report", "--show-missing"]),
        _run_step(
            "coverage json",
            [sys.executable, "-m", "coverage", "json", "-o", str(ROOT / ".test_tmp" / "coverage.json")],
        ),
        _run_step(
            "critical coverage gate",
            [sys.executable, str(ROOT / "scripts" / "check_critical_coverage.py")],
        ),
        _run_step(
            "package build (sdist/wheel)",
            # --no-isolation: usa el setuptools del extra dev en vez de descargarlo,
            # para que el gate pase sin red (informe #22, paso build).
            [sys.executable, "-m", "build", "--no-isolation", "--sdist", "--wheel", "--outdir", str(build_dir)],
        ),
        _run_step("whitespace diff check", ["git", "diff", "--check"]),
    ]


def _list_phase(phase: str, phase1_modules: tuple[str, ...], phase2_modules: tuple[str, ...], rebalanced: bool) -> None:
    origin = "rebalanceada con cache de tiempos" if rebalanced else "definicion estatica"
    if phase == "phase1":
        print(f"phase1 ({origin}): syntax-check, lint/type-check (opcionales via python -m) y:")
        for module in phase1_modules:
            print(f"  - {module}")
    elif phase == "phase2":
        print(f"phase2 ({origin}):")
        for module in phase2_modules:
            print(f"  - {module}")
        for directory in PHASE2_TEST_DISCOVER_DIRS:
            print(f"  - discover {directory}")
    else:
        print(
            "full: compileall, Ruff, mypy, Pyright global con baseline, pytest branch coverage, "
            "coverage critica, build y git diff --check"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="test_phases", description="Nexo phased test runner")
    parser.add_argument("phase", choices=("phase1", "phase2", "full"))
    parser.add_argument("--list", action="store_true", help="muestra el contenido de la fase sin ejecutar")
    parser.add_argument("--preflight", action="store_true", help="verifica tooling requerido sin ejecutar la fase")
    parser.add_argument("--skip-static", action="store_true", help="omite lint/type-check en phase1")
    parser.add_argument(
        "--no-rebalance",
        action="store_true",
        help="ignora el cache de tiempos y usa la particion estatica de fases",
    )
    args = parser.parse_args(argv)

    phase1_modules, phase2_modules, rebalanced = _effective_phases(args.no_rebalance)

    if args.preflight:
        if args.phase == "full":
            return _full_preflight()
        print(f"[PASS] {args.phase} preflight: no requiere tooling obligatorio adicional")
        return EXIT_OK

    if args.list:
        _list_phase(args.phase, phase1_modules, phase2_modules, rebalanced)
        return EXIT_OK

    if rebalanced and args.phase in ("phase1", "phase2"):
        print(
            f"[INFO] fases rebalanceadas con {_TIMINGS_FILE.name}: "
            f"phase1={len(phase1_modules)} modulos, phase2={len(phase2_modules)} modulos (--no-rebalance para desactivar)"
        )

    started = time.perf_counter()
    try:
        if args.phase == "phase1":
            results = _phase1(skip_static=args.skip_static, modules=phase1_modules)
        elif args.phase == "phase2":
            results = _phase2(modules=phase2_modules)
        else:
            results = _full()
    except Exception as exc:
        print(f"[ERROR] el runner no pudo completar {args.phase}: {exc.__class__.__name__}: {exc}")
        return EXIT_ERROR

    elapsed = time.perf_counter() - started
    failures = [name for name, code, _ in results if code != 0]
    print(f"\n{args.phase}: {len(results) - len(failures)}/{len(results)} pasos OK en {elapsed:.1f}s")
    if failures:
        print("Pasos con fallos: " + ", ".join(failures))
        return EXIT_FINDINGS
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
