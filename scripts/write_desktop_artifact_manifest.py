"""Write per-file checksums for a native Desktop release directory."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import sys
from contextlib import ExitStack
from pathlib import Path

# ``python scripts/<script>.py`` places ``scripts/`` first on ``sys.path``;
# make the repository package resolvable without requiring an editable install.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexo import __version__  # noqa: E402

_QA_PACKAGE_SUFFIXES = {
    "windows": (".exe",),
    "macos": (".dmg",),
    "linux": (".AppImage", ".deb"),
}


def _host_platform() -> str:
    value = sys.platform.lower()
    return "windows" if value.startswith("win") else "macos" if value == "darwin" else "linux"


def _host_architecture() -> str:
    value = platform.machine().lower()
    return "x64" if value in {"amd64", "x86_64", "x64"} else "arm64" if value in {"arm64", "aarch64"} else value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_manifest(
    release_dir: Path,
    *,
    platform_name: str | None = None,
    architecture: str | None = None,
    version: str = __version__,
    output: Path | None = None,
) -> Path:
    root = Path(release_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"release_dir no es un directorio: {root}")
    target = (output or root / "artifact-manifest.json").resolve()
    if not target.is_relative_to(root):
        raise ValueError("el manifest debe quedar dentro del release_dir")
    files = []
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        if path.resolve() == target:
            continue
        relative = path.relative_to(root).as_posix()
        files.append({"path": relative, "bytes": path.stat().st_size, "sha256": _sha256(path)})
    payload = {
        "schema": "nexo.desktop_artifacts",
        "version": version,
        "platform": platform_name or _host_platform(),
        "architecture": architecture or _host_architecture(),
        "files": files,
    }
    target.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return target


def prepare_qa_upload(
    release_dir: Path,
    upload_dir: Path,
    *,
    platform_name: str,
    architecture: str,
    version: str = __version__,
) -> Path:
    """Copy the native packages and metadata to a fresh CI upload directory."""
    root = release_dir.resolve()
    if upload_dir.resolve().is_relative_to(root):
        raise ValueError("el directorio de subida QA debe quedar fuera del build")
    files = [path for path in root.iterdir() if not path.is_symlink() and path.is_file()]
    packages = []
    for suffix in _QA_PACKAGE_SUFFIXES[platform_name]:
        matches = [path for path in files if path.suffix.lower() == suffix.lower()]
        if len(matches) != 1:
            raise ValueError(f"se esperaba un paquete QA {suffix} en {root}; encontrados: {len(matches)}")
        package = matches[0]
        if package.stat().st_size == 0:
            raise ValueError(f"el paquete QA {package.name} esta vacio")
        packages.append(package)
    release_mode = root / "release-mode.json"
    if release_mode not in files:
        raise ValueError(f"falta release-mode.json en {root}")

    upload_dir.mkdir()
    with ExitStack() as cleanup:
        cleanup.callback(upload_dir.rmdir)
        for source in (*packages, release_mode):
            target = upload_dir / source.name
            cleanup.callback(target.unlink, missing_ok=True)
            shutil.copy2(source, target)
        cleanup.callback((upload_dir / "artifact-manifest.json").unlink, missing_ok=True)
        manifest_path = write_manifest(
            upload_dir, platform_name=platform_name, architecture=architecture, version=version
        )
        cleanup.pop_all()
        return manifest_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a Desktop artifact checksum manifest.")
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--platform", choices=("windows", "macos", "linux"))
    parser.add_argument("--architecture", choices=("x64", "arm64"))
    parser.add_argument("--version", default=__version__)
    parser.add_argument("--qa-upload-dir", type=Path, help="Prepara la entrega QA en un directorio nuevo.")
    args = parser.parse_args(argv)
    if args.qa_upload_dir:
        try:
            manifest_path = prepare_qa_upload(
                args.release_dir,
                args.qa_upload_dir,
                platform_name=args.platform or _host_platform(),
                architecture=args.architecture or _host_architecture(),
                version=args.version,
            )
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(manifest_path)
        return 0
    print(
        write_manifest(
            args.release_dir, platform_name=args.platform, architecture=args.architecture, version=args.version
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
