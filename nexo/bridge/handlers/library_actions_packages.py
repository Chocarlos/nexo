"""Local package previews and transactions; never imports archive contents."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from nexo.archive_paths import (
    read_zip_member_bounded,
    safe_archive_member,
    validate_zip_member_count,
    verify_zip_archive_bounds,
    zip_stream_size,
)
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.data_paths import workspace_data_dir
from nexo.extras.manager import DEFAULT_EXTRA_ZIP_LIMITS, ExtraManager, ExtraManifest
from nexo.plugin_loader import _read_validated_plugin_source
from nexo.plugin_packages import PluginPackages
from nexo.skills import SkillInstaller, load_skill
from nexo.skills.installer import DEFAULT_SKILL_ZIP_LIMITS
from nexo.skills.manifest import SkillManifest

MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
MAX_EXPANDED_BYTES = 2 * MAX_ARCHIVE_BYTES
MAX_MEMBERS = 20_000
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def validate_plugin(path: Path) -> Any:
    return _read_validated_plugin_source(path, label=path.name, allowed_root=path.parent, class_name=None)


def copy_archive(source: Path, destination: Path) -> tuple[str, int]:
    if source.suffix.lower() != ".zip" or not source.is_file() or is_link_or_reparse_point(source):
        raise ValueError("Selecciona un ZIP local regular")
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as reader, destination.open("xb") as writer:
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            size += len(chunk)
            if size > MAX_ARCHIVE_BYTES:
                raise ValueError("ZIP demasiado grande")
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest(), size


def preview_archive(archive: Path, kind: str) -> dict[str, Any]:
    if kind == "plugin":
        result = PluginPackages(archive.parent).preview(archive, validate_plugin)
        result["permissions"] = {"execution": "Python con permisos del usuario al activar y reiniciar"}
        return result
    limits = DEFAULT_EXTRA_ZIP_LIMITS if kind == "extra" else DEFAULT_SKILL_ZIP_LIMITS
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        if not members or len(members) > MAX_MEMBERS:
            raise ValueError("Contenido del ZIP fuera de los limites")
        validate_zip_member_count(members, limits)
        paths = [safe_archive_member(m.filename).as_posix() for m in members]
        if len(set(paths)) != len(paths) or any(
            (m.external_attr >> 16) & 0o170000 == 0o120000 or m.flag_bits & 1 for m in members
        ):
            raise ValueError("ZIP con rutas duplicadas, cifrado o enlaces")
        archive_bytes = zip_stream_size(bundle)
        info = bundle.getinfo("manifest.json")
        try:
            raw_manifest = read_zip_member_bounded(
                bundle,
                info,
                max_bytes=64 * 1024,
                max_ratio=limits.max_ratio,
                archive_bytes=archive_bytes,
            )
        except ValueError as exc:
            if "tamano maximo por miembro" in str(exc):
                raise ValueError("Manifest demasiado grande") from exc
            raise
        data = json.loads(raw_manifest.decode("utf-8"))
        expanded_bytes = verify_zip_archive_bounds(bundle, members, limits=limits, archive_bytes=archive_bytes)
        if expanded_bytes > MAX_EXPANDED_BYTES:
            raise ValueError("Contenido del ZIP fuera de los limites")
        if kind == "extra":
            manifest = ExtraManifest.from_object(data)
            if not manifest.compatible() or manifest.archive_sha256:
                raise ValueError("Extra incompatible o manifest invalido")
            return {
                "item_id": manifest.extra_id,
                "name": manifest.extra_id,
                "version": manifest.version,
                "file_count": len(members),
                "tools": [],
                "trust_level": manifest.trust_level,
                "permissions": {"kind": manifest.kind, "trust_level": manifest.trust_level},
            }
        skill = SkillManifest.from_object(data)
        if not skill.compatible():
            raise ValueError("Skill incompatible")
        allowed = {"manifest.json", "SKILL.md", skill.instructions, *skill.resources}
        files = {p for p, m in zip(paths, members) if not m.is_dir()}
        if not files <= allowed or skill.instructions not in files or not set(skill.resources) <= files:
            raise ValueError("Skill con archivos ausentes o no declarados")
        return {
            "item_id": skill.skill_id,
            "name": skill.name,
            "version": skill.version,
            "file_count": len(members),
            "tools": list(skill.tools),
            "trust_level": skill.trust_level,
            "permissions": skill_permissions(skill),
        }


def installed_package(root: Path, kind: str, item_id: str) -> dict[str, Any]:
    if not _ID.fullmatch(item_id):
        raise ValueError("Id de paquete invalido")
    if kind == "plugin":
        return {
            **PluginPackages(root).info(item_id, validate_plugin),
            "permissions": {"execution": "Python con permisos del usuario al activar y reiniciar"},
        }
    if kind == "extra":
        records = [r for r in ExtraManager(root).list_installed() if r.manifest.extra_id == item_id]
        if len(records) != 1:
            raise ValueError("Extra no instalado")
        record = records[0]
        return {
            "item_id": item_id,
            "name": item_id,
            "version": record.manifest.version,
            "digest_sha256": record.tree_sha256,
            "trust_level": record.manifest.trust_level,
            "tools": [],
            "path": record.root,
            "permissions": {"kind": record.manifest.kind, "trust_level": record.manifest.trust_level},
        }
    skill = load_skill(root, item_id)
    if skill.source != "workspace":
        raise ValueError("Solo se puede retirar una Skill del proyecto")
    return {
        "item_id": item_id,
        "name": skill.manifest.name,
        "version": skill.manifest.version,
        "digest_sha256": skill.digest_sha256,
        "trust_level": skill.manifest.trust_level,
        "tools": list(skill.manifest.tools),
        "path": skill.root,
        "permissions": skill_permissions(skill.manifest),
    }


def skill_permissions(manifest: SkillManifest) -> dict[str, Any]:
    """Los permisos se revisan completos; nunca se recortan silenciosamente."""
    return {
        "tools": list(manifest.tools),
        "tool_scopes": dict(manifest.tool_scopes or {}),
        "allowed_modes": list(manifest.allowed_modes),
        "scope": manifest.scope,
        "requires": list(manifest.requires),
        "resources": list(manifest.resources),
    }


def package_state(target: Path, state: Path, extra_state: tuple[Path, ...] = ()) -> tuple[str, list[str]]:
    """Huella del destino y registro, incluidos archivos no declarados al retirar."""
    digest = hashlib.sha256()
    files: list[str] = []
    for base in (target, state, *extra_state):
        if is_link_or_reparse_point(base):
            raise ValueError("No se pueden revisar enlaces de paquete")
        digest.update(str(base.resolve()).encode("utf-8"))
        paths = sorted(base.rglob("*")) if base.is_dir() else [base]
        if len(paths) > MAX_MEMBERS:
            raise ValueError("Demasiados archivos para revisar")
        for path in paths:
            if is_link_or_reparse_point(path):
                raise ValueError("No se pueden revisar enlaces de paquete")
            label = path.relative_to(base).as_posix() if base.is_dir() else path.name
            digest.update(json.dumps([label, path.exists(), path.is_dir()]).encode("utf-8"))
            if path.is_file():
                content_hash = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        content_hash.update(chunk)
                digest.update(content_hash.digest())
                if base == target:
                    files.append(label)
    return digest.hexdigest(), files


def checked_target(root: Path, kind: str, item_id: str, version: str) -> tuple[Path, Path]:
    manager = (
        PluginPackages(root) if kind == "plugin" else (ExtraManager(root) if kind == "extra" else SkillInstaller(root))
    )
    # Ubicaciones gestionadas: el proyecto y su directorio de datos, que puede vivir
    # fuera si NEXO_DATA_DIR es absoluto (perfil aislado). Ambas salen de la
    # configuracion del runtime, nunca del paquete.
    managed = (root, workspace_data_dir(root).resolve())
    base = manager.root
    if is_link_or_reparse_point(base) or not any(base.resolve().is_relative_to(place) for place in managed):
        raise ValueError("Directorio de paquetes fuera del proyecto")
    target = (
        manager.target(item_id)
        if isinstance(manager, PluginPackages)
        else (base / item_id / version if kind == "extra" else base / item_id)
    )
    if not target.resolve().is_relative_to(base.resolve()) or is_link_or_reparse_point(target):
        raise ValueError("Destino de paquete invalido")
    if is_link_or_reparse_point(manager.state_path) or not any(
        manager.state_path.resolve().is_relative_to(place) for place in managed
    ):
        raise ValueError("Estado de paquetes fuera del proyecto")
    return target, manager.state_path


def install_package(root: Path, kind: str, preview: dict[str, Any], archive: Path) -> None:
    target, state_path = checked_target(root, kind, preview["item_id"], preview["version"])
    if target.exists():
        raise FileExistsError("El paquete ya esta instalado")
    previous = state_path.read_bytes() if state_path.exists() else None
    manager = (
        PluginPackages(root) if kind == "plugin" else (ExtraManager(root) if kind == "extra" else SkillInstaller(root))
    )
    try:
        if isinstance(manager, PluginPackages):
            manager.install(archive, expected_sha256=preview["digest_sha256"], validate=validate_plugin)
        else:
            manager.install(archive, expected_sha256=preview["digest_sha256"])
    except BaseException:
        # ExtraManager publica antes del indice. Revertir solo el target nuevo
        # y el indice previo si el registro falla; nunca borrar otra version.
        if target.exists():
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        if previous is None:
            state_path.unlink(missing_ok=True)
        else:
            fd, name = tempfile.mkstemp(prefix=".library-restore-", dir=state_path.parent)
            try:
                with os.fdopen(fd, "wb") as writer:
                    writer.write(previous)
                os.replace(name, state_path)
            finally:
                Path(name).unlink(missing_ok=True)
        raise
