from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from nexo.archive_paths import (
    ZipExtractionLimits,
    copy_zip_member_bounded,
    read_zip_member_bounded,
    safe_archive_member,
    validate_zip_member_count,
    zip_stream_size,
)
from nexo.archive_snapshot import archive_snapshot
from nexo.data_paths import workspace_data_dir
from nexo.skills.loader import _read_skill, load_skill
from nexo.skills.manifest import SkillManifest

_ADAPTED_SKILL_DESCRIPTION = "Skill externa adaptada a instrucciones declarativas."
_DECLARATIVE_RESOURCE_DIRS = ("references", "resources", "examples")
_DECLARATIVE_RESOURCE_SUFFIXES = frozenset({".md", ".txt", ".json", ".yaml", ".yml"})
# Tope de lectura pre-validacion: manifest.json y SKILL.md se leen del zip a
# RAM antes de cualquier chequeo; sin tope, un miembro comprimido gigante
# infla la memoria del proceso (los uploads GUI ya limitan manifest.json).
_MEMBER_READ_LIMIT = 1_048_576
DEFAULT_SKILL_ZIP_LIMITS = ZipExtractionLimits(
    max_members=256,
    max_member_bytes=2 * 1024 * 1024,
    max_total_bytes=8 * 1024 * 1024,
    max_ratio=100,
)
_FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_.-]+):\s*(.*)$")
_FRONTMATTER_ITEM = re.compile(r"^\s+-\s+(.*)$")
_FRONTMATTER_BLOCK_STYLES = frozenset({">", ">-", ">+", "|", "|-", "|+"})
_FRONTMATTER_BLOCK = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def strip_skill_md_frontmatter(text: str) -> str:
    """Descarta el bloque frontmatter inicial; la guia ya muestra sus metadatos."""
    return _FRONTMATTER_BLOCK.sub("", text.lstrip("\ufeff"), count=1)


def _safe_member(name: str) -> Path:
    return safe_archive_member(name)


def _read_member(
    bundle: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_ratio: int = 100,
    archive_bytes: int | None = None,
) -> bytes:
    resolved_bytes = zip_stream_size(bundle) if archive_bytes is None else archive_bytes
    try:
        return read_zip_member_bounded(
            bundle,
            info,
            max_bytes=_MEMBER_READ_LIMIT,
            max_ratio=max_ratio,
            archive_bytes=resolved_bytes,
        )
    except ValueError as exc:
        if "tamano maximo por miembro" in str(exc):
            raise ValueError(f"archivo de la Skill demasiado grande: {info.filename}") from exc
        raise


def _frontmatter_scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1]
    return value.strip()


def _frontmatter_flow_list(raw: str) -> list[str]:
    values = raw.strip()[1:-1].split(",")
    return [_frontmatter_scalar(item) for item in values if item.strip()]


def _join_block_scalar(style: str, lines: list[str]) -> str:
    separator = "\n" if style.startswith("|") else " "
    return separator.join(lines).strip()


def _parse_skill_md_frontmatter(text: str) -> dict[str, Any]:
    """Lee el bloque YAML inicial (``---`` ... ``---``) de un SKILL.md sin dependencias.

    Cubre el subconjunto del estandar de mercado (pares clave/valor, listas en
    linea o por items y escalares plegados). Las lineas que no encajan se
    ignoran para no rechazar Skills validas; sin bloque cerrado devuelve {}.
    """
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, Any] = {}
    last_key = ""
    block_key, block_style, block_lines = "", "", []
    for line in lines[1:]:
        if block_key:
            if not line.strip() or line[:1] in {" ", "\t"}:
                block_lines.append(line.strip())
                continue
            fields[block_key] = _join_block_scalar(block_style, block_lines)
            block_key = ""
        if line.strip() == "---":
            return fields
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        item = _FRONTMATTER_ITEM.match(line)
        if item and last_key:
            current = fields.get(last_key)
            if not isinstance(current, list):
                current = [] if current in (None, "") else [str(current)]
            current.append(_frontmatter_scalar(item.group(1)))
            fields[last_key] = current
            continue
        match = _FRONTMATTER_KEY.match(line)
        if not match:
            continue
        key, raw = match.group(1), match.group(2).strip()
        last_key = key
        if raw.startswith("[") and raw.endswith("]"):
            fields[key] = _frontmatter_flow_list(raw)
        elif raw in _FRONTMATTER_BLOCK_STYLES:
            block_key, block_style, block_lines = key, raw[0], []
        else:
            fields[key] = _frontmatter_scalar(raw)
    return {}  # bloque sin cierre: el texto no es frontmatter valido


def _frontmatter_tags(fields: Mapping[str, Any]) -> tuple[str, ...]:
    raw: list[str] = []
    for key in ("tags", "triggers"):
        value = fields.get(key)
        if isinstance(value, str):
            raw.append(value)
        elif isinstance(value, (list, tuple)):
            raw.extend(str(item) for item in value)
    tags: list[str] = []
    seen: set[str] = set()
    for item in raw:
        tag = item.strip()[:64]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return tuple(tags[:16])


def _derive_skill_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw.lower()).strip("-.")
    return slug[:64].rstrip(".-") or "external-skill"


def _collect_directory_resources(source: Path) -> tuple[str, ...]:
    found: set[str] = set()
    for folder in _DECLARATIVE_RESOURCE_DIRS:
        base = source / folder
        if not base.is_dir():
            continue
        for item in base.rglob("*"):
            if item.is_symlink():
                raise ValueError("la Skill no puede contener enlaces simbolicos")
            if item.is_file() and item.suffix.lower() in _DECLARATIVE_RESOURCE_SUFFIXES:
                found.add(item.relative_to(source).as_posix())
    return tuple(sorted(found))


def _collect_archive_resources(names: Iterable[str]) -> tuple[str, ...]:
    found: set[str] = set()
    for name in names:
        path = PurePosixPath(name.replace("\\", "/"))
        if len(path.parts) < 2 or path.parts[0] not in _DECLARATIVE_RESOURCE_DIRS:
            continue
        if path.suffix.lower() in _DECLARATIVE_RESOURCE_SUFFIXES:
            found.add(path.as_posix())
    return tuple(sorted(found))


def _adapted_manifest(fields: Mapping[str, Any], *, fallback_name: str, resources: tuple[str, ...]) -> SkillManifest:
    name = str(fields.get("name", "")).strip() or fallback_name
    manifest = SkillManifest(
        skill_id=_derive_skill_id(name),
        name=name,
        version=str(fields.get("version", "")).strip() or "1.0.0",
        api_version="1",
        description=str(fields.get("description", "")).strip() or _ADAPTED_SKILL_DESCRIPTION,
        resources=resources,
        tags=_frontmatter_tags(fields),
    )
    manifest.validate()
    return manifest


class SkillInstaller:
    """Install declarative workspace Skills without imports or code execution."""

    def __init__(self, workspace_path: Path, *, limits: ZipExtractionLimits | None = None) -> None:
        self.workspace = Path(workspace_path).resolve()
        self.root = self.workspace / "skills"
        self.state_path = workspace_data_dir(self.workspace) / "skills_installed.json"
        self.limits = limits or DEFAULT_SKILL_ZIP_LIMITS

    def install(
        self,
        source: Path,
        *,
        expected_sha256: str = "",
        limits: ZipExtractionLimits | None = None,
    ) -> dict[str, Any]:
        source = Path(source).expanduser().resolve()
        if source.is_dir():
            return self._install_directory(source)
        if not source.is_file() or source.suffix.lower() != ".zip":
            raise ValueError("la Skill debe ser un directorio o un archivo .zip")
        active_limits = limits or self.limits
        with archive_snapshot(source) as (verified_archive, archive_digest):
            expected = expected_sha256.strip().lower()
            if expected and (not re.fullmatch(r"[0-9a-f]{64}", expected) or archive_digest != expected):
                raise ValueError("sha256 del archivo de Skill no coincide")
            with zipfile.ZipFile(verified_archive) as bundle:
                members = bundle.infolist()
                validate_zip_member_count(members, active_limits)
                archive_bytes = zip_stream_size(bundle)
                manifest_info = next((item for item in members if item.filename == "manifest.json"), None)
                if manifest_info is not None:
                    manifest = SkillManifest.from_object(
                        json.loads(
                            _read_member(
                                bundle,
                                manifest_info,
                                max_ratio=active_limits.max_ratio,
                                archive_bytes=archive_bytes,
                            ).decode("utf-8")
                        )
                    )
                else:
                    skill_md = next((item for item in members if item.filename == "SKILL.md"), None)
                    if skill_md is None:
                        raise ValueError("la Skill no contiene manifest.json ni SKILL.md en la raiz")
                    manifest = _adapted_manifest(
                        _parse_skill_md_frontmatter(
                            _read_member(
                                bundle,
                                skill_md,
                                max_ratio=active_limits.max_ratio,
                                archive_bytes=archive_bytes,
                            ).decode("utf-8", errors="replace")
                        ),
                        fallback_name=source.stem,
                        resources=_collect_archive_resources(item.filename for item in members if not item.is_dir()),
                    )
                self._validate_install(manifest)
                safe_members = [_safe_member(item.filename) for item in members]
                if len(set(safe_members)) != len(safe_members):
                    raise ValueError("la Skill contiene rutas duplicadas")
                target = self._target(manifest.skill_id)
                if target.exists():
                    raise FileExistsError(f"la Skill ya esta instalada: {manifest.skill_id}")
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = Path(tempfile.mkdtemp(prefix=".skill-", dir=target.parent))
                try:
                    self._extract(
                        bundle,
                        members,
                        safe_members,
                        temporary,
                        manifest,
                        strict=manifest_info is not None,
                        limits=active_limits,
                    )
                    if manifest_info is None and not (temporary / "manifest.json").is_file():
                        (temporary / "manifest.json").write_text(
                            json.dumps(manifest.to_dict(), ensure_ascii=True, sort_keys=True, indent=2) + "\n",
                            encoding="utf-8",
                        )
                    return self._publish(temporary, target, manifest, archive_digest)
                except Exception:
                    shutil.rmtree(temporary, ignore_errors=True)
                    raise

    def remove(self, skill_id: str) -> None:
        target = self._target(skill_id)
        if not target.is_dir():
            raise KeyError(f"Skill de workspace no instalada: {skill_id}")
        shutil.rmtree(target)
        state = [item for item in self._read_state() if item.get("id") != skill_id]
        self._write_state(state)

    def _install_directory(self, source: Path) -> dict[str, Any]:
        manifest_path = source / "manifest.json"
        if manifest_path.is_file():
            manifest = SkillManifest.from_object(json.loads(manifest_path.read_text(encoding="utf-8")))
        else:
            instructions = source / "SKILL.md"
            if not instructions.is_file():
                raise ValueError("la Skill externa necesita manifest.json o SKILL.md")
            manifest = _adapted_manifest(
                _parse_skill_md_frontmatter(instructions.read_text(encoding="utf-8", errors="replace")),
                fallback_name=source.name,
                resources=_collect_directory_resources(source),
            )
        self._validate_install(manifest)
        target = self._target(manifest.skill_id)
        if target.exists():
            raise FileExistsError(f"la Skill ya esta instalada: {manifest.skill_id}")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".skill-", dir=target.parent))
        try:
            self._copy_declarative_tree(source, temporary, manifest)
            if not (temporary / "manifest.json").is_file():
                (temporary / "manifest.json").write_text(
                    json.dumps(manifest.to_dict(), ensure_ascii=True, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8",
                )
            return self._publish(temporary, target, manifest, "")
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def _publish(self, temporary: Path, target: Path, manifest: SkillManifest, archive_sha256: str) -> dict[str, Any]:
        # El catalogo ignora el staging oculto. Validar antes del rename evita
        # publicar instrucciones o recursos ausentes; el indice se escribe
        # atomicamente y un fallo de registro revierte solo este nuevo target.
        _read_skill(temporary, source="workspace")
        os.replace(temporary, target)
        try:
            return self._record(manifest, archive_sha256)
        except BaseException:
            shutil.rmtree(target)
            raise

    def _copy_declarative_tree(self, source: Path, target: Path, manifest: SkillManifest) -> None:
        allowed = {"SKILL.md", manifest.instructions, "manifest.json", *manifest.resources}
        for item in source.rglob("*"):
            if item.is_symlink():
                raise ValueError("la Skill no puede contener enlaces simbolicos")
            if not item.is_file():
                continue
            relative = item.relative_to(source).as_posix()
            if relative not in allowed:
                continue
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, destination)

    def _extract(
        self,
        bundle: zipfile.ZipFile,
        members: list[zipfile.ZipInfo],
        safe_members: list[Path],
        target: Path,
        manifest: SkillManifest,
        *,
        strict: bool = True,
        limits: ZipExtractionLimits | None = None,
    ) -> None:
        active_limits = limits or self.limits
        validate_zip_member_count(members, active_limits)
        archive_bytes = zip_stream_size(bundle)
        total_written = 0
        allowed = {"manifest.json", manifest.instructions, "SKILL.md", *manifest.resources}
        for info, safe_name in zip(members, safe_members):
            if info.is_dir():
                if strict:
                    (target / safe_name).mkdir(parents=True, exist_ok=True)
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError("la Skill no puede contener enlaces simbolicos")
            if safe_name.as_posix() not in allowed:
                if strict:
                    raise ValueError(f"archivo no declarado por la Skill: {safe_name.as_posix()}")
                continue  # SKILL.md adaptada: lo no declarativo se descarta
            destination = target / safe_name
            destination.parent.mkdir(parents=True, exist_ok=True)
            total_written += copy_zip_member_bounded(
                bundle,
                info,
                destination,
                limits=active_limits,
                total_written=total_written,
                archive_bytes=archive_bytes,
            )

    def _validate_install(self, manifest: SkillManifest) -> None:
        if not manifest.compatible():
            raise ValueError("la Skill no es compatible con esta plataforma o arquitectura")
        # Sin este chequeo el descubrimiento descarta la copia de workspace con
        # "Skill duplicada omitida" y el registro falla con un error oscuro.
        if (Path(__file__).with_name("builtin") / manifest.skill_id).is_dir():
            raise ValueError(f"el id de Skill colisiona con una builtin: {manifest.skill_id}")
        installed = {str(item.get("id", "")) for item in self._read_state()}
        missing: list[str] = []
        for item in manifest.requires:
            if item in installed or (self.root / item).is_dir():
                continue
            try:
                load_skill(self.workspace, item)
            except (KeyError, OSError, ValueError):
                missing.append(item)
        if missing:
            raise ValueError("faltan dependencias de Skill: " + ", ".join(missing))

    def _target(self, skill_id: str) -> Path:
        if (
            not skill_id
            or Path(skill_id).name != skill_id
            or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for char in skill_id)
        ):
            raise ValueError("id de Skill invalido")
        target = (self.root / skill_id).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("destino de Skill invalido")
        return target

    def _record(self, manifest: SkillManifest, archive_sha256: str) -> dict[str, Any]:
        record = load_skill(self.workspace, manifest.skill_id)
        payload = {
            "id": manifest.skill_id,
            "version": manifest.version,
            "archive_sha256": archive_sha256,
            "digest_sha256": record.digest_sha256,
        }
        state = [item for item in self._read_state() if item.get("id") != manifest.skill_id]
        state.append(payload)
        self._write_state(state)
        return {**manifest.to_dict(), **payload, "path": record.root.relative_to(self.workspace).as_posix()}

    def _read_state(self) -> list[dict[str, Any]]:
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return []
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []

    def _write_state(self, values: list[dict[str, Any]]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="skills-installed-", suffix=".json", dir=self.state_path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(values, handle, ensure_ascii=True, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.state_path)
        finally:
            Path(temporary).unlink(missing_ok=True)
