"""Build the Electron desktop package through a temporary output directory.

On some Windows installations, electron-builder can extract Electron under a
Documents-backed workspace but fail the final directory rename with EPERM. The
temporary output keeps builder's internal rename outside that protected path and
then copies the completed artifacts back into desktop/release.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from desktop_signing import (
    SigningError,
    assert_release_signed,
    assert_signing_ready,
    is_windows,
    release_artifacts,
    sign_windows_file,
    sign_windows_files,
)
from generate_desktop_brand import generate_brand_assets
from write_desktop_artifact_manifest import write_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = REPO_ROOT / "desktop"
RELEASE_DIR = DESKTOP_DIR / "release"
RELEASE_DEV_DIR = DESKTOP_DIR / "release-dev"
RELEASE_UNSIGNED_DIR = DESKTOP_DIR / "release-unsigned"
RELEASE_DIR_ENV = "NEXO_DESKTOP_RELEASE_DIR"
RELEASE_DEV_DIR_ENV = "NEXO_DESKTOP_RELEASE_DEV_DIR"
REMOVE_RETRY_DELAYS_SECONDS = (0.2, 0.5, 1.0)
WINDOWS_TRANSIENT_LOCK_WINERRORS = {5, 32, 33}
BUILDER_CONFIG_PATH = DESKTOP_DIR / "electron-builder.yml"


def _tool(name: str) -> str:
    if os.name == "nt":
        return f"{name}.cmd"
    return name


def _run(command: list[str]) -> None:
    subprocess.run(command, cwd=DESKTOP_DIR, check=True)


def _is_windowsish() -> bool:
    return os.name == "nt" or sys.platform.startswith(("win", "cygwin", "msys"))


def _is_windows_transient_remove_error(error: OSError) -> bool:
    winerror = getattr(error, "winerror", None)
    return (
        isinstance(error, PermissionError)
        or winerror in WINDOWS_TRANSIENT_LOCK_WINERRORS
        or error.errno in {errno.EACCES, errno.EPERM}
    )


def _locked_release_dir_error(path: Path, attempts: int, error: OSError) -> RuntimeError:
    return RuntimeError(
        "Could not remove existing desktop release directory "
        f"{path} after {attempts} attempts because Windows reported it is locked. "
        "Close Nexo Desktop/Electron, any Explorer window in the release directory, "
        "wait for antivirus or indexing scans to finish, then rerun the desktop build. "
        f"Original error: {error}"
    )


def _remove_existing(
    path: Path,
    *,
    retry_delays: tuple[float, ...] = REMOVE_RETRY_DELAYS_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    if not path.exists():
        return
    attempts = len(retry_delays) + 1
    for attempt in range(attempts):
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return
        except OSError as error:
            if not _is_windowsish() or not _is_windows_transient_remove_error(error):
                raise
            if attempt == attempts - 1:
                raise _locked_release_dir_error(path, attempts, error) from error
            sleep(retry_delays[attempt])


def _copy_artifacts(source: Path, destination: Path) -> None:
    if destination.exists() and any(destination.iterdir()):
        marker = destination / "artifact-manifest.json"
        try:
            previous = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("El destino contiene archivos ajenos a un build Desktop; no se borra.") from exc
        if previous.get("schema") != "nexo.desktop_artifacts":
            raise ValueError("El destino no contiene un manifiesto de build Desktop valido.")
        known = {item["path"] for item in previous.get("files", [])}
        known.update({"artifact-manifest.json", "SHA256SUMS.txt"})
        if any(p.relative_to(destination).as_posix() not in known for p in destination.rglob("*") if p.is_file()):
            raise ValueError("El destino contiene archivos no registrados; no se borra.")
    _remove_existing(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target)
        else:
            shutil.copy2(child, target)


def _copy_prepackaged_installers(source: Path, destination: Path) -> None:
    """Copia el instalador y sus metadatos sin pisar ``*-unpacked`` ya firmado."""

    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        if child.is_dir():
            continue
        shutil.copy2(child, destination / child.name)


def _find_prepackaged_dir(release_dir: Path) -> Path:
    candidates = [release_dir / "win-unpacked"]
    if not candidates[0].is_dir() and release_dir.is_dir():
        candidates = sorted(path for path in release_dir.glob("*-unpacked") if path.is_dir())
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise ValueError(f"falta el arbol *-unpacked previo en {release_dir} para --from-prepackaged")


def _builder_config_text(
    *,
    require_signed: bool,
    output_dir: Path,
    app_version: str | None = None,
    allow_builder_signing: bool = True,
) -> str:
    """Render a full config because electron-builder 26 rejects nested CLI overrides."""

    config = BUILDER_CONFIG_PATH.read_text(encoding="utf-8")
    sign_in_builder = require_signed and allow_builder_signing
    replacements = {
        "  output: release": f"  output: {json.dumps(str(output_dir))}",
        "  forceCodeSigning: true": f"  forceCodeSigning: {str(sign_in_builder).lower()}",
        "  signExecutable: true": f"  signExecutable: {str(sign_in_builder).lower()}",
    }
    for original, replacement in replacements.items():
        if config.count(original) != 1:
            raise RuntimeError(f"Configuracion electron-builder inesperada: {original.strip()}")
        config = config.replace(original, replacement, 1)

    if not sign_in_builder:
        return _append_app_version(config, app_version)

    cert_sha1 = os.environ.get("NEXO_WIN_CERT_SHA1", "").strip()
    cert_subject = os.environ.get("NEXO_WIN_CERT_SUBJECT_NAME", "").strip()
    certificate_lines: list[str] = []
    if cert_sha1:
        certificate_lines.append(f"    certificateSha1: {json.dumps(cert_sha1)}")
    if cert_subject:
        certificate_lines.append(f"    certificateSubjectName: {json.dumps(cert_subject)}")
    if certificate_lines:
        anchor = "  signtoolOptions:\n"
        config = config.replace(anchor, anchor + "\n".join(certificate_lines) + "\n", 1)
    return _append_app_version(config, app_version)


def _append_app_version(config: str, app_version: str | None) -> str:
    """Inyecta la version QA como extraMetadata; package.json del repo queda intacto."""

    if not app_version:
        return config
    return f"{config}\nextraMetadata:\n  version: {json.dumps(app_version)}\n"


def _write_temporary_builder_config(
    *,
    require_signed: bool,
    output_dir: Path,
    app_version: str | None = None,
    allow_builder_signing: bool = True,
) -> Path:
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=".electron-builder-",
        suffix=".yml",
        dir=DESKTOP_DIR,
        delete=False,
    ) as handle:
        handle.write(
            _builder_config_text(
                require_signed=require_signed,
                output_dir=output_dir,
                app_version=app_version,
                allow_builder_signing=allow_builder_signing,
            )
        )
        return Path(handle.name)


def _non_empty_path(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


_APP_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$")


def _app_version(value: str) -> str:
    """Version semver simple para builds QA de upgrade/rollback; package.json no cambia."""

    if not _APP_VERSION_RE.fullmatch(value.strip()):
        raise argparse.ArgumentTypeError("must be a simple semver like 0.2.0 or 0.2.0-qa.1")
    return value.strip()


def _resolve_output_dir(value: str, *, source: str) -> Path:
    if not value.strip():
        raise ValueError(f"{source} must not be empty when set")
    return Path(value).expanduser().resolve()


def _release_env_var(*, require_signed: bool) -> str:
    return RELEASE_DIR_ENV if require_signed else RELEASE_DEV_DIR_ENV


def _default_release_dir(*, require_signed: bool) -> Path:
    return RELEASE_DIR if require_signed else RELEASE_DEV_DIR


def _validate_unsigned_release_dir(path: Path) -> Path:
    """Protege el --output-dir de --unsigned-release (NEXO-2a4.36).

    Politica conservadora: el destino nunca puede ser el repo, desktop/ ni un ancestro
    de ellos, ni el directorio de release firmado; y si ya existe y no esta vacio solo
    se admite un build unsigned-release previo (release-mode.json) sin archivos ajenos.
    """

    resolved = path.resolve()
    for protected in (REPO_ROOT, DESKTOP_DIR):
        if resolved == protected or resolved in protected.parents:
            raise ValueError(f"--output-dir no puede ser {protected} ni uno de sus ancestros: {resolved}")
    signed_dirs = {RELEASE_DIR.resolve()}
    env_signed = os.environ.get(RELEASE_DIR_ENV)
    if env_signed and env_signed.strip():
        signed_dirs.add(Path(env_signed).expanduser().resolve())
    if resolved in signed_dirs:
        raise ValueError(f"--unsigned-release no puede escribir en el directorio de release firmado: {resolved}")
    if resolved.exists() and not resolved.is_dir():
        raise ValueError(f"--output-dir existe y no es un directorio: {resolved}")
    if resolved.is_dir() and any(resolved.iterdir()):
        try:
            mode = json.loads((resolved / "release-mode.json").read_text(encoding="utf-8")).get("mode")
        except (OSError, ValueError, AttributeError):
            mode = None
        if mode != "unsigned-release":
            raise ValueError(
                f"--output-dir {resolved} no esta vacio y no es un build unsigned-release previo; "
                "no se sobrescribe (puede contener artefactos firmados o archivos ajenos)"
            )
    return resolved


def _selected_release_dir(*, require_signed: bool, output_dir: str | None) -> Path:
    if output_dir is not None:
        return _resolve_output_dir(output_dir, source="--output-dir")

    env_var = _release_env_var(require_signed=require_signed)
    env_value = os.environ.get(env_var)
    if env_value is not None:
        return _resolve_output_dir(env_value, source=env_var)

    return _default_release_dir(require_signed=require_signed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Nexo Desktop package artifacts.")
    parser.add_argument("--dir", action="store_true", help="Build unpacked app directory only.")
    parser.add_argument(
        "--output-dir",
        type=_non_empty_path,
        help=(
            "Directorio final explicito para artefactos; "
            f"por defecto usa {RELEASE_DIR_ENV} o desktop/release firmado, "
            f"y {RELEASE_DEV_DIR_ENV} o desktop/release-dev unsigned-dev."
        ),
    )
    parser.add_argument(
        "--require-signed",
        action="store_true",
        help="Exige firma Authenticode valida en artefactos Windows finales (default).",
    )
    parser.add_argument(
        "--unsigned-dev",
        action="store_true",
        help="Permite artefactos Windows unsigned solo para QA local/dev.",
    )
    parser.add_argument(
        "--unsigned-release", action="store_true", help="Release explicita sin firma, con hashes y metadatos."
    )
    parser.add_argument(
        "--app-version",
        type=_app_version,
        help=(
            "Version QA explicita del paquete via extraMetadata (p. ej. 0.2.0 para probar "
            "upgrade/rollback instalado); no modifica desktop/package.json."
        ),
    )
    parser.add_argument(
        "--no-sign",
        action="store_true",
        help="Construye/empaqueta el canal signed sin leer secretos ni invocar firma en este paso.",
    )
    parser.add_argument(
        "--from-prepackaged",
        action="store_true",
        help="Empaqueta el instalador desde <output-dir>/win-unpacked ya firmado sin recompilar.",
    )
    parser.add_argument(
        "--finalize-signed",
        action="store_true",
        help="Verifica firmas del release y genera release-mode.json y artifact-manifest.json.",
    )
    args = parser.parse_args(argv)
    if sum((args.require_signed, args.unsigned_dev, args.unsigned_release)) > 1:
        parser.error("--require-signed, --unsigned-dev y --unsigned-release son mutuamente excluyentes")
    if args.unsigned_release and args.dir:
        parser.error("--unsigned-release requiere el instalador; no admite --dir")
    if args.from_prepackaged and (args.dir or args.unsigned_dev or args.unsigned_release or args.finalize_signed):
        parser.error("--from-prepackaged solo admite --require-signed (con o sin --no-sign)")
    if args.finalize_signed and (args.dir or args.unsigned_dev or args.unsigned_release or args.no_sign):
        parser.error("--finalize-signed solo aplica al cierre de --require-signed")
    if args.no_sign and (args.unsigned_dev or args.unsigned_release):
        parser.error("--no-sign solo aplica al canal --require-signed")

    require_signed = not (args.unsigned_dev or args.unsigned_release)
    try:
        release_dir = (
            _validate_unsigned_release_dir(
                _resolve_output_dir(args.output_dir or str(RELEASE_UNSIGNED_DIR), source="--output-dir")
            )
            if args.unsigned_release
            else _selected_release_dir(require_signed=require_signed, output_dir=args.output_dir)
        )
    except ValueError as error:
        parser.error(str(error))

    try:
        if args.finalize_signed:
            if is_windows():
                assert_release_signed(release_dir, include_installer=True)
            else:
                print(
                    "nexo desktop package macOS/Linux no product-gated: "
                    "Windows Authenticode es el primary release gate; "
                    "signing/notarization multiplataforma aun no esta implementado"
                )
        elif args.from_prepackaged:
            if not args.no_sign and is_windows():
                assert_signing_ready()
            try:
                unpacked_dir = _find_prepackaged_dir(release_dir)
            except ValueError as error:
                parser.error(str(error))
            with tempfile.TemporaryDirectory(prefix="nexo-desktop-installer-") as temp_dir:
                output_dir = Path(temp_dir)
                temporary_config = _write_temporary_builder_config(
                    require_signed=require_signed,
                    output_dir=output_dir,
                    app_version=args.app_version,
                    allow_builder_signing=not args.no_sign,
                )
                try:
                    _run(
                        [
                            _tool("npx"),
                            "electron-builder",
                            f"--config={temporary_config}",
                            "--prepackaged",
                            str(unpacked_dir),
                        ]
                    )
                finally:
                    temporary_config.unlink(missing_ok=True)
                _copy_prepackaged_installers(output_dir, release_dir)
            if not args.no_sign and is_windows():
                artifacts = release_artifacts(release_dir, include_installer=True)
                sign_windows_files(artifacts)
                assert_release_signed(release_dir, include_installer=True)
        else:
            if require_signed and not args.no_sign and is_windows():
                assert_signing_ready()

            with tempfile.TemporaryDirectory(prefix="nexo-desktop-release-") as temp_dir:
                output_dir = Path(temp_dir)
                # Electron Builder consumes every platform icon from the canonical
                # generated brand directory. Regenerate it from the tracked SVG so
                # a stale or locally modified derivative can never enter a package.
                generate_brand_assets()

                _run([_tool("npm"), "run", "build:sidecar"])
                if is_windows():
                    _run([sys.executable, str(REPO_ROOT / "scripts" / "build_cli_windows.py")])
                if require_signed and not args.no_sign and is_windows():
                    sign_windows_file(DESKTOP_DIR / "resources" / "bin" / "win" / "nexo-bridge.exe")
                _run([_tool("npm"), "run", "build"])

                temporary_config = _write_temporary_builder_config(
                    require_signed=require_signed,
                    output_dir=output_dir,
                    app_version=args.app_version,
                    allow_builder_signing=not args.no_sign,
                )
                try:
                    builder_command = [_tool("npx"), "electron-builder", f"--config={temporary_config}"]
                    if args.dir:
                        builder_command.append("--dir")
                    _run(builder_command)
                finally:
                    temporary_config.unlink(missing_ok=True)

                _copy_artifacts(output_dir, release_dir)

            if require_signed and not args.no_sign and is_windows():
                artifacts = release_artifacts(release_dir, include_installer=not args.dir)
                sign_windows_files(artifacts)
                assert_release_signed(release_dir, include_installer=not args.dir)
            elif require_signed and not args.no_sign:
                print(
                    "nexo desktop package macOS/Linux no product-gated: "
                    "Windows Authenticode es el primary release gate; "
                    "signing/notarization multiplataforma aun no esta implementado"
                )
            elif args.unsigned_release:
                print(f"nexo desktop package RELEASE UNSIGNED: {release_dir}; verificar SHA-256 antes de instalar")
            elif not require_signed:
                print(f"nexo desktop package DEV UNSIGNED: {release_dir}; no distribuir como producto final")

        if args.no_sign:
            print(f"nexo desktop package etapa sin firma lista: {release_dir}")
            return 0

        # The mocked release wrapper tests intentionally skip the physical copy;
        # keep the checksum contract deterministic for that boundary as well.
        release_dir.mkdir(parents=True, exist_ok=True)
        mode = "unsigned-release" if args.unsigned_release else "signed" if require_signed else "unsigned-dev"
        (release_dir / "release-mode.json").write_text(
            json.dumps(
                {
                    "schema": "nexo.desktop_release",
                    "mode": mode,
                    "signed": require_signed and is_windows(),
                    "distributable": not args.unsigned_dev,
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        manifest_path = write_manifest(release_dir)
        if args.unsigned_release:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            lines = [f"{item['sha256']}  {item['path']}" for item in manifest["files"]]
            import hashlib

            lines.append(f"{hashlib.sha256(manifest_path.read_bytes()).hexdigest()}  {manifest_path.name}")
            (release_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"manifest de artefactos Desktop: {manifest_path}")
    except SigningError as exc:
        print(f"nexo desktop package SIGNING_NOT_READY: {exc}", file=sys.stderr)
        return 2

    print(f"nexo desktop package listo: {release_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
