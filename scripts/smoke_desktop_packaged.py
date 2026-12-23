"""Smoke-test an unpacked Nexo Desktop package on its native platform.

The Electron main process exits with code 0 under NEXO_DESKTOP_SMOKE=1 only
after the packaged sidecar proves its offline startup composition: an active
conversation catalog, a command catalog, and an acknowledged clean shutdown.
This script wraps that contract so local QA can smoke a `win-unpacked` (or `win-arm64-unpacked`)
directory without relying on manual env setup.
"""

from __future__ import annotations

import argparse
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop_signing import is_windows

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = REPO_ROOT / "desktop"
DEFAULT_RELEASE_DIR = DESKTOP_DIR / "release-dev"
RELEASE_DEV_DIR_ENV = "NEXO_DESKTOP_RELEASE_DEV_DIR"
APP_EXE_NAME = "Nexo Desktop.exe"
SMOKE_ENV = "NEXO_DESKTOP_SMOKE"
SMOKE_SUCCESS_MARKER = "DESKTOP_SMOKE_OK:"
DEFAULT_TIMEOUT_SECONDS = 120
MAX_CAPTURED_OUTPUT_CHARS = 4000


class SmokeError(RuntimeError):
    """Raised when the packaged desktop smoke cannot complete."""


def _non_empty_path(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return parsed


def _resolve_release_dir(value: str, *, source: str) -> Path:
    if not value.strip():
        raise ValueError(f"{source} must not be empty when set")
    return Path(value).expanduser().resolve()


def _selected_release_dir(release_dir: str | None) -> Path:
    if release_dir is not None:
        return _resolve_release_dir(release_dir, source="--release-dir")

    env_value = os.environ.get(RELEASE_DEV_DIR_ENV)
    if env_value is not None:
        return _resolve_release_dir(env_value, source=RELEASE_DEV_DIR_ENV)

    return DEFAULT_RELEASE_DIR


def _windows_unpacked_dir_name() -> str:
    """electron-builder nombra el directorio por arquitectura: win-unpacked (x64), win-arm64-unpacked."""

    return "win-arm64-unpacked" if platform.machine().lower() in {"arm64", "aarch64"} else "win-unpacked"


def _app_executable(release_dir: Path) -> Path:
    if is_windows():
        native = release_dir / _windows_unpacked_dir_name() / APP_EXE_NAME
        if native.is_file():
            return native
        # Un unico paquete de otra arquitectura (p. ej. Python x64 emulado en
        # ARM64) sigue siendo el artefacto nativo construido en esta maquina.
        candidates = sorted(release_dir.glob(f"win*-unpacked/{APP_EXE_NAME}"))
        return candidates[0] if len(candidates) == 1 else native
    if sys.platform == "darwin":
        candidates = sorted(release_dir.glob("mac*/Nexo Desktop.app/Contents/MacOS/Nexo Desktop"))
        if candidates:
            return candidates[0]
        return release_dir / "mac" / "Nexo Desktop.app" / "Contents" / "MacOS" / "Nexo Desktop"
    candidates = sorted(release_dir.glob("linux*-unpacked/nexo-desktop"))
    if candidates:
        return candidates[0]
    return release_dir / "linux-unpacked" / "nexo-desktop"


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value)


def _captured_text(value: object) -> str:
    text = _text(value)
    text = text.strip()
    if len(text) > MAX_CAPTURED_OUTPUT_CHARS:
        return f"{text[:MAX_CAPTURED_OUTPUT_CHARS]}... [truncated]"
    return text


def _output_detail(*, stdout: object, stderr: object) -> str:
    parts: list[str] = []
    stderr_text = _captured_text(stderr)
    stdout_text = _captured_text(stdout)
    if stderr_text:
        parts.append(f"stderr:\n{stderr_text}")
    if stdout_text:
        parts.append(f"stdout:\n{stdout_text}")
    return "\n" + "\n".join(parts) if parts else ""


def _contains_success_marker(*, stdout: object, stderr: object) -> bool:
    """Check the process output for Electron's composed-smoke result."""

    return SMOKE_SUCCESS_MARKER in _text(stdout) or SMOKE_SUCCESS_MARKER in _text(stderr)


def _run_packaged_app(app_exe: Path, *, timeout: int) -> None:
    env = os.environ.copy()
    # A parent developer shell may have cloud fallback enabled for other work.
    # The packaged composition smoke must never inherit that egress capability.
    env.update(
        {
            SMOKE_ENV: "1",
            "NEXO_MODEL_PRIVACY_MODE": "local_first",
            "NEXO_ALLOW_CLOUD_FALLBACK": "0",
            "NEXO_ASK_BEFORE_CLOUD": "1",
        }
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        # Procesos hijos de Chromium pueden retener el perfil unos instantes tras salir
        # la app (visto en Windows ARM64): no convertir eso en un fallo del smoke.
        with tempfile.TemporaryDirectory(prefix="nexo-desktop-smoke-profile-", ignore_cleanup_errors=True) as profile:
            private_root = Path(profile).resolve()
            # APPDATA also isolates Electron app.getPath('userData'), not just Chromium.
            env.update(
                {
                    "APPDATA": str(private_root / "roaming"),
                    "LOCALAPPDATA": str(private_root / "local"),
                    "NEXO_DATA_HOME": str(private_root / "data"),
                    "NEXO_DATA_DIR": str(private_root / "data"),
                    "NEXO_LICENSE_FILE": str(private_root / "license.json"),
                }
            )
            completed = subprocess.run(
                [str(app_exe), f"--user-data-dir={Path(profile).resolve()}"],
                cwd=app_exe.parent,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=creationflags,
            )
    except subprocess.TimeoutExpired as exc:
        detail = _output_detail(stdout=exc.stdout, stderr=exc.stderr)
        raise SmokeError(
            f"Nexo Desktop packaged smoke timed out after {timeout}s: {app_exe}. "
            "The app did not exit after the sidecar became ready."
            f"{detail}"
        ) from exc

    if completed.returncode != 0:
        detail = _output_detail(stdout=completed.stdout, stderr=completed.stderr)
        raise SmokeError(f"Nexo Desktop packaged smoke exited {completed.returncode}: {app_exe}{detail}")
    if not _contains_success_marker(stdout=completed.stdout, stderr=completed.stderr):
        detail = _output_detail(stdout=completed.stdout, stderr=completed.stderr)
        raise SmokeError(
            "Nexo Desktop packaged smoke exited cleanly without proving sidecar composition "
            f"({SMOKE_SUCCESS_MARKER} missing): {app_exe}{detail}"
        )


def _run_smoke(release_dir: Path, *, timeout: int) -> Path:
    app_exe = _app_executable(release_dir)
    if not app_exe.is_file():
        raise SmokeError(
            f"packaged app executable not found: {app_exe}. "
            "Build it natively with `cd desktop && npm run dist:dir:dev` or pass --release-dir."
        )
    _run_packaged_app(app_exe, timeout=timeout)
    return app_exe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test unpacked Nexo Desktop on this platform.")
    location = parser.add_mutually_exclusive_group()
    location.add_argument(
        "--executable", type=_non_empty_path, help="Ejecutable instalado o AppImage nativo a verificar."
    )
    location.add_argument(
        "--release-dir",
        type=_non_empty_path,
        help=(
            f"Directory containing win-unpacked/win-arm64-unpacked; default is {RELEASE_DEV_DIR_ENV} or {DEFAULT_RELEASE_DIR}."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=_positive_int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Seconds to wait for the smoke process to exit cleanly. Default: {DEFAULT_TIMEOUT_SECONDS}.",
    )
    args = parser.parse_args(argv)

    try:
        if args.executable:
            app_exe = Path(args.executable).expanduser().resolve()
            if not app_exe.is_file():
                raise SmokeError(f"packaged app executable not found: {app_exe}")
            _run_packaged_app(app_exe, timeout=args.timeout)
        else:
            release_dir = _selected_release_dir(args.release_dir)
            app_exe = _run_smoke(release_dir, timeout=args.timeout)
    except (SmokeError, ValueError) as exc:
        print(f"SMOKE_FAILED: {exc}", file=sys.stderr)
        return 2

    print(f"SMOKE_OK: packaged desktop proved offline sidecar composition and exited cleanly: {app_exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
