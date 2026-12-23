"""Paso de lint del gate: ``ruff check .`` y ``ruff format --check .``.

Un solo paso para que ``scripts/test_phases.py`` mantenga sus 11 pasos (el
runner acepta un comando por paso). Ejecuta siempre ambos chequeos y falla si
cualquiera falla, para reportar en una corrida todos los problemas.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

COMMANDS: tuple[tuple[str, ...], ...] = (
    ("ruff", "check", "."),
    ("ruff", "format", "--check", "."),
)


def main() -> int:
    exit_code = 0
    for command in COMMANDS:
        completed = subprocess.run([sys.executable, "-m", *command], cwd=ROOT, check=False)
        if completed.returncode != 0:
            print(f"[FAIL] {' '.join(command)} (exit {completed.returncode})", flush=True)
            exit_code = exit_code or completed.returncode
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
