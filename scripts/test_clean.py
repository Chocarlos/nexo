from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def clean_bytecode(root: Path) -> tuple[int, int]:
    removed_pyc = 0
    removed_dirs = 0
    for pyc_file in root.rglob("*.pyc"):
        try:
            pyc_file.unlink()
            removed_pyc += 1
        except FileNotFoundError:
            continue
    for cache_dir in sorted(root.rglob("__pycache__"), key=lambda path: len(path.parts), reverse=True):
        if not cache_dir.is_dir():
            continue
        shutil.rmtree(cache_dir, ignore_errors=True)
        removed_dirs += 1
    return removed_pyc, removed_dirs


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    removed_pyc, removed_dirs = clean_bytecode(root)
    print(f"Bytecode limpio: {removed_pyc} .pyc, {removed_dirs} __pycache__")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=root,
        check=False,
    )
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
