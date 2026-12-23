"""Offline runtime updates for an explicitly configured, inactive managed installation.

This is not an Electron self-updater. The launcher owns the installation target;
the renderer can only name ZIP/JSON pairs in the project's fixed update inbox.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import nexo
from nexo.archive_paths import read_zip_member_bounded, zip_stream_size
from nexo.archive_snapshot import archive_snapshot
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.updater import ReleaseUpdater, _version_tuple

ROOT_ENV = "NEXO_MANAGED_RUNTIME_ROOT"
MARKER = ".nexo-runtime-installation.json"
_PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def _no_links(path: Path) -> None:
    if any(is_link_or_reparse_point(item) for item in (path, *path.parents)):
        raise ValueError("update_path_link")


def installation(data_dir: Path, project_root: Path) -> tuple[ReleaseUpdater | None, str]:
    configured = os.environ.get(ROOT_ENV, "").strip()
    if not configured:
        return None, "managed_runtime_not_configured"
    root = Path(configured).expanduser()
    if not root.is_absolute() or not root.is_dir():
        return None, "managed_runtime_invalid"
    _no_links(root)
    root = root.resolve()
    # Neither loaded Python/Electron files nor project/user data can be replaced.
    protected = (
        Path(nexo.__file__).resolve(),
        Path(sys.executable).resolve(),
        data_dir.resolve(),
        project_root.resolve(),
    )
    if any(item == root or root in item.parents or item in root.parents for item in protected):
        return None, "managed_runtime_active_or_protected"
    marker_path = root / MARKER
    _no_links(marker_path)
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    if (
        not isinstance(marker, dict)
        or marker.get("schema") != "nexo.managed_runtime"
        or marker.get("product") != "nexo-agent"
    ):
        return None, "managed_runtime_marker_invalid"
    version = str(marker.get("version", ""))
    _version_tuple(version)
    # A marker never authorizes replacing a live installation. The launcher must
    # quiesce it first; presence of an active lock is a fail-closed refusal.
    if (root / ".nexo-runtime-active").exists():
        return None, "managed_runtime_active"
    _no_links(root.parent / ".nexo-rollback")
    return ReleaseUpdater(root, current_version=version), "offline_runtime_only"


def inbox(data_dir: Path) -> Path:
    path = data_dir / "updates"
    _no_links(path)
    return path


def package_paths(data_dir: Path, package_id: object) -> tuple[Path, Path]:
    if not isinstance(package_id, str) or not _PACKAGE.fullmatch(package_id) or package_id in {".", ".."}:
        raise ValueError("invalid_package_id")
    folder = inbox(data_dir)
    archive, manifest = folder / f"{package_id}.zip", folder / f"{package_id}.json"
    _no_links(archive)
    _no_links(manifest)
    if manifest.stat().st_size > 64 * 1024:
        raise ValueError("update_manifest_too_large")
    return archive, manifest


def inspect_package(data_dir: Path, package_id: object, updater: ReleaseUpdater) -> tuple[dict[str, Any], str]:
    archive, manifest = package_paths(data_dir, package_id)
    checked = updater.inspect(archive, manifest)
    payload = checked.to_dict()
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    return payload, digest


def list_packages(data_dir: Path, updater: ReleaseUpdater) -> list[dict[str, Any]]:
    folder = inbox(data_dir)
    if not folder.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.zip"))[:30]:
        try:
            check, _ = inspect_package(data_dir, path.stem, updater)
            rows.append(
                {
                    "id": path.stem,
                    "version": check["version"],
                    "channel": check["channel"],
                    "signature_status": check["signature_status"],
                }
            )
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            # Invalid packages never become selectable candidates.
            continue
    return rows


def apply_package(
    data_dir: Path, package_id: object, updater: ReleaseUpdater, expected: dict[str, Any], manifest_hash: str
) -> None:
    archive, manifest = package_paths(data_dir, package_id)
    raw_manifest = manifest.read_bytes()
    if hashlib.sha256(raw_manifest).hexdigest() != manifest_hash:
        raise ValueError("update_changed")
    # Copy from an immutable open snapshot, not from a renderer-supplied path.
    with (
        archive_snapshot(archive) as (source, digest),
        tempfile.TemporaryDirectory(prefix="nexo-approved-update-") as temporary,
    ):
        if digest != expected["archive_sha256"]:
            raise ValueError("update_changed")
        folder = Path(temporary)
        safe_archive, safe_manifest = folder / "release.zip", folder / "release.json"
        with safe_archive.open("wb") as sink:
            import shutil

            source.seek(0)
            shutil.copyfileobj(source, sink)
        safe_manifest.write_bytes(raw_manifest)
        # Persist the version identity inside the signed archive, so a new
        # sidecar can discover the installed version and roll back after restart.
        with zipfile.ZipFile(safe_archive) as bundle:
            marker_info = bundle.getinfo(f"payload/{MARKER}")
            if (marker_info.external_attr >> 16) & 0o170000 == 0o120000 or marker_info.flag_bits & 1:
                raise ValueError("update_marker_invalid")
            raw_marker = read_zip_member_bounded(
                bundle,
                marker_info,
                max_bytes=64 * 1024,
                max_ratio=updater.limits.max_ratio,
                archive_bytes=zip_stream_size(bundle),
            )
            marker = json.loads(raw_marker)
            if marker != {"schema": "nexo.managed_runtime", "product": "nexo-agent", "version": expected["version"]}:
                raise ValueError("update_marker_mismatch")
        # Stable signatures remain mandatory; no renderer-controlled unsigned opt-in.
        updater.apply(safe_archive, safe_manifest)


def rollback_versions(updater: ReleaseUpdater) -> list[str]:
    # Authoritative durable rollback index; never accept arbitrary paths or names.
    versions: list[str] = []
    for item in updater._read_rollback_entries():
        value = item.get("to", "")
        try:
            _version_tuple(value)
            backup = updater._find_backup(value)
            _no_links(backup)
        except (OSError, ValueError, KeyError):
            continue
        versions.append(value)
    return versions[:30]
