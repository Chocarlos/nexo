"""Build the standalone Windows CLI from the current checkout."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from build_desktop_sidecar import SOURCE_DATE_EPOCH, _pyinstaller_version

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if sys.platform != "win32":
        raise SystemExit("Este paquete CLI requiere Windows.")
    _pyinstaller_version()
    output = ROOT / "desktop" / "resources" / "bin" / "win"
    output.mkdir(parents=True, exist_ok=True)
    build = ROOT / ".test_tmp" / "pyinstaller-cli"
    env = os.environ.copy()
    env.update({"SOURCE_DATE_EPOCH": SOURCE_DATE_EPOCH, "PYTHONHASHSEED": "0"})
    subprocess.run(
        [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
            "--onefile", "--console", "--name", "nexo",
            "--distpath", str(output), "--workpath", str(build / "work"),
            "--specpath", str(build / "spec"), "--paths", str(ROOT),
            "--collect-data", "nexo", str(ROOT / "desktop" / "sidecar" / "nexo_cli_entry.py"),
        ],
        cwd=ROOT, env=env, check=True,
    )
    if not (output / "nexo.exe").is_file():
        raise SystemExit("PyInstaller no produjo nexo.exe.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
