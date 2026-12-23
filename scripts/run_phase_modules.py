"""Run pytest modules one by one, timing each (helper for test_phases.py).

Se ejecuta en su propio interprete para que scripts/test_phases.py conserve el
aislamiento por subproceso. Emite un JSON {modulo: segundos}
para que el runner por fases cachee duraciones y rebalancee phase1/phase2.

Usage:
  python scripts/run_phase_modules.py --timings-out timings.json tests.test_a tests.test_b
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_phase_modules", description="pytest por modulo con tiempos")
    parser.add_argument("--timings-out", default="", help="ruta donde escribir el JSON {modulo: segundos}")
    parser.add_argument("modules", nargs="+", help="modulos de test (ej. tests.test_contracts)")
    args = parser.parse_args(argv)

    timings: dict[str, float] = {}
    failed: list[str] = []
    for module in args.modules:
        started = time.perf_counter()
        target = _module_to_test_target(module)
        completed = subprocess.run([sys.executable, "-m", "pytest", target, "-q"], cwd=ROOT, check=False)
        elapsed = time.perf_counter() - started
        timings[module] = round(elapsed, 3)
        ok = completed.returncode == 0
        print(f"  [{'PASS' if ok else 'FAIL'}] {module} ({elapsed:.1f}s)")
        if not ok:
            failed.append(module)

    if args.timings_out:
        out_path = Path(args.timings_out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(timings, indent=2, sort_keys=True), encoding="utf-8")
        except OSError as exc:
            print(f"  [WARN] no se pudo escribir el JSON de tiempos: {exc.__class__.__name__}")

    if failed:
        print(f"  modulos con fallos: {', '.join(failed)}")
        return 1
    return 0


def _module_to_test_target(module: str) -> str:
    if module.startswith("tests."):
        return module.replace(".", "/") + ".py"
    return module


if __name__ == "__main__":
    raise SystemExit(main())
