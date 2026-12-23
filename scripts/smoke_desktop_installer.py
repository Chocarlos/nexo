"""Smoke-test a Windows desktop installer (signed by default).

The smoke installs the NSIS installer into a temporary per-user directory,
proves offline sidecar composition in a private profile, and runs the uninstaller.
It is intentionally Windows-only; other platforms skip unless --require-installer
is used.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop_installer_registry import product_installations
from desktop_signing import (
    INSTALLER_PATTERN,
    RELEASE_DIR,
    SigningError,
    VerificationPolicy,
    assert_paths_signed,
    is_windows,
)
from smoke_desktop_packaged import SmokeError as PackagedSmokeError
from smoke_desktop_packaged import _run_packaged_app
from write_desktop_artifact_manifest import _sha256

APP_EXE_NAME = "Nexo Desktop.exe"
SIDECAR_RELATIVE_PATH = Path("resources") / "bin" / "nexo-bridge.exe"
UNINSTALLER_PATTERN = "Uninstall*.exe"


class SmokeError(RuntimeError):
    """Raised when the installer smoke cannot complete a required step."""


def _latest_installer(release_dir: Path) -> Path | None:
    installers = [path for path in release_dir.glob(INSTALLER_PATTERN) if path.is_file()]
    if not installers:
        return None
    return max(installers, key=lambda path: path.stat().st_mtime)


def _run(command: list[str], *, timeout: int) -> None:
    completed = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise SmokeError(f"comando fallo ({completed.returncode}): {' '.join(command)}\n{detail}")


def _wait_for_path(path: Path, *, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.25)
    raise SmokeError(f"no aparecio el path esperado tras instalar: {path}")


def _launch(app_exe: Path, *, seconds: float) -> None:
    _run_packaged_app(app_exe, timeout=max(1, math.ceil(seconds)))


def _unsigned_manifest(installer: Path) -> dict[str, dict]:
    """Local QA integrity, not publisher authentication; explicitly opt-in only."""
    root = installer.parent.resolve()
    try:
        mode = json.loads((root / "release-mode.json").read_text(encoding="utf-8"))
        manifest = json.loads((root / "artifact-manifest.json").read_text(encoding="utf-8"))
        if (
            mode
            != {"schema": "nexo.desktop_release", "mode": "unsigned-release", "signed": False, "distributable": True}
            or manifest.get("schema") != "nexo.desktop_artifacts"
            or manifest.get("platform") != "windows"
        ):
            raise ValueError("metadata no corresponde a unsigned-release Windows")
        entries = {}
        for entry in manifest["files"]:
            name = entry["path"]
            path = root / name
            if (
                not name
                or "\\" in name
                or ":" in name
                or Path(name).is_absolute()
                or ".." in Path(name).parts
                or Path(name).as_posix() != name
                or not path.resolve().is_relative_to(root)
                or name in entries
            ):
                raise ValueError("ruta fuera del release o duplicada")
            entries[name] = entry
        for required in (installer.name, "release-mode.json"):
            _check_hash(root / required, entries[required])
        unpacked = "win-arm64-unpacked/" if manifest.get("architecture") == "arm64" else "win-unpacked/"
        installed = {name.removeprefix(unpacked): entry for name, entry in entries.items() if name.startswith(unpacked)}
        for required in (APP_EXE_NAME, SIDECAR_RELATIVE_PATH.as_posix(), "resources/app.asar"):
            if required not in installed:
                raise ValueError(f"manifest sin archivo requerido: {required}")
        return installed
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SmokeError(f"release unsigned invalido: {exc}") from exc


def _check_hash(path: Path, entry: dict) -> None:
    if not path.is_file() or path.stat().st_size != entry["bytes"] or _sha256(path) != entry["sha256"]:
        raise SmokeError(f"checksum/tamano no coincide: {path}")


def _wait_for_uninstall(app_exe: Path, *, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while app_exe.exists():
        if time.monotonic() >= deadline:
            raise SmokeError(f"desinstalador dejo el ejecutable instalado: {app_exe}")
        time.sleep(0.25)


def _installed_signed_paths(install_dir: Path) -> tuple[Path, ...]:
    app_exe = install_dir / APP_EXE_NAME
    sidecar = install_dir / SIDECAR_RELATIVE_PATH
    paths = [app_exe]
    if not sidecar.is_file():
        raise SmokeError(f"instalacion sin sidecar: {sidecar}")
    paths.append(sidecar)
    return tuple(paths)


def _run_smoke(
    installer: Path,
    *,
    launch_seconds: float,
    install_timeout: int,
    uninstall_timeout: int,
    unsigned_release: bool = False,
) -> None:
    if product_installations():
        raise SmokeError("QA NSIS requiere un perfil Windows sin Nexo Desktop instalado; usa una cuenta o VM dedicada")
    installed_manifest = _unsigned_manifest(installer) if unsigned_release else None
    policy = None if unsigned_release else VerificationPolicy.from_env()
    if not unsigned_release:
        assert_paths_signed((installer,), policy=policy)
    temp_root = Path(tempfile.mkdtemp(prefix="nexo-desktop-installer-smoke-"))
    install_dir = temp_root / "Nexo Desktop"
    installed = False
    try:
        _run([str(installer), "/S", f"/D={install_dir}"], timeout=install_timeout)
        installed = True
        app_exe = install_dir / APP_EXE_NAME
        _wait_for_path(app_exe, timeout=20)
        if installed_manifest is not None:
            for name, entry in installed_manifest.items():
                _check_hash(install_dir / name, entry)
        else:
            assert_paths_signed(_installed_signed_paths(install_dir), policy=policy)
        _launch(app_exe, seconds=launch_seconds)
    finally:
        try:
            uninstallers = sorted(install_dir.glob(UNINSTALLER_PATTERN)) if install_dir.exists() else []
            if uninstallers:
                _run([str(uninstallers[0]), "/S"], timeout=uninstall_timeout)
                _wait_for_uninstall(install_dir / APP_EXE_NAME, timeout=uninstall_timeout)
            elif installed:
                raise SmokeError(f"instalacion sin uninstaller detectable en {install_dir}")
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke install/sidecar/uninstall de Windows; firma por defecto.")
    parser.add_argument("--release-dir", type=Path, default=RELEASE_DIR)
    parser.add_argument("--installer", type=Path)
    parser.add_argument(
        "--unsigned-release", action="store_true", help="QA local explicita: verifica manifest SHA-256 en vez de firma"
    )
    parser.add_argument("--require-installer", action="store_true", help="falla si no hay instalador o no es Windows")
    parser.add_argument(
        "--smoke-timeout",
        "--launch-seconds",
        dest="launch_seconds",
        type=float,
        default=120.0,
        help="plazo de composicion offline; --launch-seconds es alias de compatibilidad",
    )
    parser.add_argument("--install-timeout", type=int, default=180)
    parser.add_argument("--uninstall-timeout", type=int, default=120)
    args = parser.parse_args(argv)
    if not math.isfinite(args.launch_seconds) or args.launch_seconds <= 0:
        parser.error("--smoke-timeout debe ser positivo y finito")

    if not is_windows():
        print("SMOKE_SKIPPED: installer smoke solo corre en Windows")
        return 2 if args.require_installer else 0

    installer = args.installer
    if installer is None:
        installer = _latest_installer(args.release_dir)
        if installer is None:
            print(f"SMOKE_SKIPPED: no hay instalador en {args.release_dir / INSTALLER_PATTERN}")
            return 2 if args.require_installer else 0
    elif not installer.exists():
        print(f"SMOKE_FAILED: instalador no encontrado: {installer}", file=sys.stderr)
        return 2

    try:
        _run_smoke(
            installer,
            launch_seconds=args.launch_seconds,
            install_timeout=args.install_timeout,
            uninstall_timeout=args.uninstall_timeout,
            unsigned_release=args.unsigned_release,
        )
    except (SigningError, SmokeError, PackagedSmokeError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"SMOKE_FAILED: {exc}", file=sys.stderr)
        return 2

    assurance = "unsigned-release con SHA-256" if args.unsigned_release else "firmado"
    print(f"SMOKE_OK: instalador {assurance} instala, prueba sidecar offline y desinstala: {installer}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
