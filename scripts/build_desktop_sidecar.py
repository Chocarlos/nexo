"""Build a deterministic, auditable Nexo Desktop sidecar.

Packaged builds need a frozen ``nexo-bridge`` binary in
``desktop/resources/bin/<platform>/`` (see ``_platform_dir``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_ROOT = REPO_ROOT / "desktop"
ENTRYPOINT = DESKTOP_ROOT / "sidecar" / "nexo_bridge_entry.py"
BUILD_ROOT = REPO_ROOT / ".test_tmp" / "pyinstaller"
CONSTRAINTS = REPO_ROOT / "constraints-sidecar.txt"
SOURCE_DATE_EPOCH = "1704067200"


def _platform_dir() -> str:
    return "win" if sys.platform.startswith("win") else "mac" if sys.platform == "darwin" else "linux"


def _binary_name() -> str:
    return "nexo-bridge.exe" if sys.platform.startswith("win") else "nexo-bridge"


def _pinned_pyinstaller() -> str:
    for line in CONSTRAINTS.read_text(encoding="utf-8").splitlines():
        if line.lower().startswith("pyinstaller=="):
            return line.split("==", 1)[1].strip()
    raise SystemExit(f"No existe pin PyInstaller en {CONSTRAINTS}")


def _pyinstaller_version() -> str:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--version"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("PyInstaller no esta instalado; instala con constraints-sidecar.txt") from exc
    version = result.stdout.strip()
    expected = _pinned_pyinstaller()
    if version != expected:
        raise SystemExit(f"PyInstaller {version} no coincide con el pin {expected}")
    return version


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pyz_sha256(binary: Path) -> str:
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(binary))
    pyz_entries = [name for name in archive.toc if name.startswith("PYZ") and name.endswith(".pyz")]
    if len(pyz_entries) != 1:
        raise SystemExit(f"Se esperaba un PYZ en {binary}; encontrados: {pyz_entries}")
    return hashlib.sha256(archive.extract(pyz_entries[0])).hexdigest()


def _assert_no_machine_path(*paths: Path) -> None:
    forbidden = str(Path.home()).encode().lower()
    for path in paths:
        if path.exists() and forbidden in path.read_bytes().lower():
            raise SystemExit(f"Ruta absoluta de usuario detectada en artefacto: {path}")


def _sanitize_xref(path: Path) -> None:
    """Keep PyInstaller's import graph while replacing host-specific paths."""
    content = path.read_bytes()
    user_path = re.escape(str(Path.home()).encode())
    content = re.sub(user_path, b"<user>", content, flags=re.IGNORECASE)
    path.write_bytes(content)


def main() -> int:
    pyinstaller = _pyinstaller_version()
    out_dir = DESKTOP_ROOT / "resources" / "bin" / _platform_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"SOURCE_DATE_EPOCH": SOURCE_DATE_EPOCH, "PYTHONHASHSEED": "0"})
    xref = BUILD_ROOT / "work" / "nexo-bridge" / "xref-nexo-bridge.html"
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--name",
        "nexo-bridge",
        "--distpath",
        str(out_dir),
        "--workpath",
        str(BUILD_ROOT / "work"),
        "--specpath",
        str(BUILD_ROOT / "spec"),
        "--paths",
        str(REPO_ROOT),
        "--collect-data",
        "nexo",
        str(ENTRYPOINT),
    ]
    subprocess.run(command, cwd=REPO_ROOT, env=env, check=True)
    binary = out_dir / _binary_name()
    if not binary.is_file() or not xref.is_file():
        raise SystemExit("PyInstaller no produjo el binario o xref esperado")
    _sanitize_xref(xref)
    _assert_no_machine_path(binary, xref)
    manifest = {
        "sha256": _sha256(binary),
        "pyz_sha256": _pyz_sha256(binary),
        "python": sys.version.split()[0],
        "pyinstaller": pyinstaller,
        "platform": sys.platform,
        "source_date_epoch": SOURCE_DATE_EPOCH,
        "pythonhashseed": "0",
    }
    binary.with_name(binary.name + ".manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"nexo desktop sidecar listo: {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
