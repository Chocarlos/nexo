"""Portabilidad gobernada de proyectos Nexo (export/import versionado, I9.1)."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from nexo.archive_paths import (
    ZipExtractionLimits,
    read_zip_member_bounded,
    safe_archive_member,
    verify_zip_archive_bounds,
)
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.data_paths import workspace_data_dir
from nexo.operational_memory import OperationalMemory
from nexo.patch_record import PatchRecordStore
from nexo.redaction import redact_known_secrets, redact_sensitive_text

PORTABILITY_SCHEMA = "nexo.project_export/1"
PORTABILITY_SCHEMA_VERSION = 1

ALLOWLIST_ENTRY_TYPES: tuple[str, ...] = (
    "metadata",
    "preferences",
    "instructions",
    "skills_refs",
    "hooks_refs",
    "portable_memory",
    "portable_checkpoints",
)

EXCLUDED_CATEGORIES: tuple[str, ...] = (
    "raw_memory",
    "prompts_history",
    "tool_bodies",
    "full_databases",
    "credentials_secrets",
    "egress_grants",
    "pending_approvals",
)

DEFAULT_PORTABILITY_LIMITS = ZipExtractionLimits(
    max_members=128,
    max_member_bytes=512 * 1024,
    max_total_bytes=4 * 1024 * 1024,
    max_ratio=100,
)

INTEROPERABLE_SUBSET_SCOPE = (
    "Declarative project instructions (NEXO.md, .nexo/rules/*.md), declarative local-strict preferences "
    "(preferences.json), skill/hook digest references without executable bodies (skills_refs.json, hooks_refs.json), "
    "and optional user-selected redacted failure summaries (memory.json) and patch checkpoint metadata (checkpoints.json). "
    "Raw prompts, tool bodies, secrets, databases, grants, and pending approvals are never interoperable or exported."
)

_FORBIDDEN_FILE_SUFFIXES = frozenset({".sqlite", ".sqlite3", ".db", ".py", ".sh", ".ps1", ".bat", ".exe", ".dll"})
_MAX_MEMORY_ITEMS = 50
_MAX_CHECKPOINT_ITEMS = 100


class ProjectPortabilityError(ValueError):
    """Error controlado en exportacion o importacion portable de proyectos."""

    def __init__(self, message: str, *, code: str = "portability_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PortableEntrySpec:
    path: str
    kind: str
    sha256: str
    size_bytes: int

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "kind": self.kind,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True)
class ProjectExportPreview:
    schema: str
    schema_version: int
    workspace: str
    include_memory: bool
    include_checkpoints: bool
    allowlist_types: tuple[str, ...]
    excluded_categories: tuple[str, ...]
    excluded_detected: tuple[str, ...]
    entries: tuple[PortableEntrySpec, ...]
    limits: dict[str, int]
    interoperable_scope: str = INTEROPERABLE_SUBSET_SCOPE

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "preview": True,
            "workspace": self.workspace,
            "include_memory": self.include_memory,
            "include_checkpoints": self.include_checkpoints,
            "allowlist_types": list(self.allowlist_types),
            "excluded_categories": list(self.excluded_categories),
            "excluded_detected": list(self.excluded_detected),
            "entries": [entry.to_dict() for entry in self.entries],
            "limits": dict(self.limits),
            "interoperable_scope": self.interoperable_scope,
        }


@dataclass(frozen=True)
class ProjectExportResult:
    schema: str
    schema_version: int
    archive_path: str
    preview_only: bool
    include_memory: bool
    include_checkpoints: bool
    entries: tuple[PortableEntrySpec, ...]
    excluded_categories: tuple[str, ...]
    excluded_detected: tuple[str, ...]
    manifest_sha256: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "archive_path": self.archive_path,
            "preview_only": self.preview_only,
            "include_memory": self.include_memory,
            "include_checkpoints": self.include_checkpoints,
            "entries": [entry.to_dict() for entry in self.entries],
            "excluded_categories": list(self.excluded_categories),
            "excluded_detected": list(self.excluded_detected),
            "manifest_sha256": self.manifest_sha256,
        }


@dataclass(frozen=True)
class ProjectImportResult:
    schema: str
    schema_version: int
    target_workspace: str
    preview_only: bool
    imported_entries: tuple[str, ...]
    enforced_policy: dict[str, object]
    reauthorization_required: tuple[dict[str, object], ...]
    pending_approvals_count: int
    imported_memory_count: int
    imported_checkpoints_count: int
    rollback_verified: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "target_workspace": self.target_workspace,
            "preview_only": self.preview_only,
            "imported_entries": list(self.imported_entries),
            "enforced_policy": dict(self.enforced_policy),
            "reauthorization_required": [dict(item) for item in self.reauthorization_required],
            "pending_approvals_count": self.pending_approvals_count,
            "imported_memory_count": self.imported_memory_count,
            "imported_checkpoints_count": self.imported_checkpoints_count,
            "rollback_verified": self.rollback_verified,
        }


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(payload: object) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (int(info.external_attr) >> 16) & 0o170000
    return mode == 0o120000


def _assert_safe_dir_chain(path: Path) -> None:
    resolved = path.expanduser()
    for candidate in (resolved, *resolved.parents):
        if is_link_or_reparse_point(candidate):
            raise ProjectPortabilityError(
                f"Ruta insegura (symlink/reparse no permitido): {candidate}",
                code="unsafe_symlink",
            )


def _detect_excluded_sources(workspace: Path, data_dir: Path) -> tuple[str, ...]:
    detected: list[str] = []
    if (workspace / ".env").exists():
        detected.append(".env (credentials_secrets)")
    for folder in ("conversations", "approvals", "grants", "licenses", "prompts"):
        candidate = data_dir / folder
        if candidate.exists():
            detected.append(f"{candidate.name}/ (excluded)")
    for pattern in ("*.sqlite", "*.sqlite3", "*.db", "*secret*", "*credential*"):
        for found in data_dir.glob(pattern):
            detected.append(f"{found.name} (excluded)")
    for script in workspace.glob(".nexo/hooks/*"):
        if script.is_file():
            detected.append(f".nexo/hooks/{script.name} (tool_bodies)")
    return tuple(sorted(dict.fromkeys(detected)))


def _collect_hook_refs(workspace: Path, data_dir: Path) -> list[dict[str, object]]:
    # Importante: nunca exportar cuerpos de scripts ni aceptar aprobaciones previas al importar.
    hooks_file = data_dir / "hooks_registry.json"
    if not hooks_file.exists() or is_link_or_reparse_point(hooks_file):
        return []
    try:
        raw = json.loads(hooks_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw_hooks = raw.get("hooks", {}) if isinstance(raw, dict) else {}
    if not isinstance(raw_hooks, dict):
        return []
    refs: list[dict[str, object]] = []
    for hook_id in sorted(raw_hooks):
        entry = raw_hooks[hook_id]
        if not isinstance(entry, dict):
            continue
        refs.append(
            {
                "hook_id": str(hook_id),
                "event": str(entry.get("event", "")),
                "command": redact_known_secrets(str(entry.get("command", "")), 200),
                "matcher": str(entry.get("matcher", "")),
                "sha256": str(entry.get("sha256", "")),
                "approved": False,
                "reauthorization_required": True,
            }
        )
    del workspace
    return refs


def _collect_skill_refs(workspace: Path) -> list[dict[str, object]]:
    skills_dir = workspace / ".nexo" / "skills"
    if not skills_dir.exists() or is_link_or_reparse_point(skills_dir):
        return []
    refs: list[dict[str, object]] = []
    for manifest_file in sorted(skills_dir.glob("*/manifest.json")):
        if is_link_or_reparse_point(manifest_file):
            continue
        try:
            data = manifest_file.read_bytes()
            parsed = json.loads(data.decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        refs.append(
            {
                "skill_id": str(parsed.get("id") or manifest_file.parent.name),
                "version": str(parsed.get("version", "")),
                "manifest_sha256": _sha256_bytes(data),
                "reauthorization_required": True,
            }
        )
    return refs


def _collect_portable_memory(data_dir: Path) -> list[dict[str, object]]:
    snapshot = OperationalMemory.for_data_dir(data_dir).snapshot()
    items: list[dict[str, object]] = []
    for pattern in snapshot.failure_patterns[:_MAX_MEMORY_ITEMS]:
        items.append(
            {
                "module_path": redact_known_secrets(pattern.module_path, 200),
                "error_signature": redact_sensitive_text(pattern.error_signature, 200),
                "successful_fix_summary": redact_sensitive_text(pattern.successful_fix_summary, 300),
                "confidence": round(float(pattern.confidence), 4),
            }
        )
    return items


def _collect_portable_checkpoints(data_dir: Path) -> list[dict[str, object]]:
    records = PatchRecordStore(data_dir).list_all()
    items: list[dict[str, object]] = []
    for rec in records[-_MAX_CHECKPOINT_ITEMS:]:
        items.append(
            {
                "patch_id": rec.patch_id,
                "mission_id": rec.mission_id,
                "affected_paths": list(rec.affected_paths),
                "timestamp": rec.timestamp,
                "risk_class": rec.risk_class,
                "applied_by": rec.applied_by,
                "validation_result": rec.validation_result,
                "patch_digest": rec.patch_digest,
            }
        )
    return items


def _build_export_blobs(
    workspace: Path,
    *,
    include_memory: bool,
    include_checkpoints: bool,
    data_dir: Path | None = None,
) -> tuple[dict[str, tuple[str, bytes]], tuple[str, ...]]:
    root = workspace.resolve()
    _assert_safe_dir_chain(root)
    resolved_data = (data_dir.resolve() if data_dir is not None else workspace_data_dir(root)).resolve()
    _assert_safe_dir_chain(resolved_data)

    blobs: dict[str, tuple[str, bytes]] = {}
    project_payload = {
        "schema": PORTABILITY_SCHEMA,
        "schema_version": PORTABILITY_SCHEMA_VERSION,
        "project_name": root.name,
        "exported_at": _now_utc(),
        "local_strict_policy": {
            "privacy_mode": "local_only",
            "allow_cloud_fallback": False,
            "permission_mode": "ask",
        },
        "excluded_categories": list(EXCLUDED_CATEGORIES),
        "interoperable_scope": INTEROPERABLE_SUBSET_SCOPE,
    }
    blobs["project.json"] = ("metadata", _json_bytes(project_payload))

    preferences_payload = {
        "schema": PORTABILITY_SCHEMA,
        "privacy_mode": "local_only",
        "allow_cloud_fallback": False,
        "permission_mode": "ask",
        "reauthorize_hooks": True,
    }
    prefs_file = resolved_data / "portability_preferences.json"
    if prefs_file.is_file() and not is_link_or_reparse_point(prefs_file):
        try:
            loaded_prefs = json.loads(prefs_file.read_text(encoding="utf-8"))
            if isinstance(loaded_prefs, dict):
                for key in ("mode", "reasoning_effort", "default_backend"):
                    if key in loaded_prefs:
                        preferences_payload[key] = loaded_prefs[key]
        except (OSError, ValueError):
            pass
    blobs["preferences.json"] = ("preferences", _json_bytes(preferences_payload))

    nexo_md = root / "NEXO.md"
    if nexo_md.is_file() and not is_link_or_reparse_point(nexo_md):
        clean_md = redact_known_secrets(nexo_md.read_text(encoding="utf-8", errors="replace"), 128 * 1024)
        blobs["instructions/NEXO.md"] = ("instructions", clean_md.encode("utf-8"))

    rules_dir = root / ".nexo" / "rules"
    if rules_dir.is_dir() and not is_link_or_reparse_point(rules_dir):
        for rule_file in sorted(rules_dir.glob("*.md")):
            if is_link_or_reparse_point(rule_file) or not rule_file.is_file():
                continue
            rel_posix = posixpath.join("instructions", "rules", rule_file.name)
            safe_archive_member(rel_posix)
            clean_rule = redact_known_secrets(rule_file.read_text(encoding="utf-8", errors="replace"), 64 * 1024)
            blobs[rel_posix] = ("instructions", clean_rule.encode("utf-8"))

    blobs["skills_refs.json"] = ("skills_refs", _json_bytes({"skills": _collect_skill_refs(root)}))
    blobs["hooks_refs.json"] = ("hooks_refs", _json_bytes({"hooks": _collect_hook_refs(root, resolved_data)}))

    if include_memory:
        blobs["memory.json"] = (
            "portable_memory",
            _json_bytes({"failure_patterns": _collect_portable_memory(resolved_data)}),
        )

    if include_checkpoints:
        blobs["checkpoints.json"] = (
            "portable_checkpoints",
            _json_bytes({"checkpoints": _collect_portable_checkpoints(resolved_data)}),
        )

    excluded_detected = _detect_excluded_sources(root, resolved_data)
    return blobs, excluded_detected


def preview_project_export(
    workspace: Path,
    *,
    include_memory: bool = False,
    include_checkpoints: bool = False,
    data_dir: Path | None = None,
) -> ProjectExportPreview:
    root = workspace.resolve()
    blobs, excluded_detected = _build_export_blobs(
        root,
        include_memory=include_memory,
        include_checkpoints=include_checkpoints,
        data_dir=data_dir,
    )
    entries = tuple(
        PortableEntrySpec(
            path=path,
            kind=kind,
            sha256=_sha256_bytes(data),
            size_bytes=len(data),
        )
        for path, (kind, data) in sorted(blobs.items())
    )
    return ProjectExportPreview(
        schema=PORTABILITY_SCHEMA,
        schema_version=PORTABILITY_SCHEMA_VERSION,
        workspace=str(root),
        include_memory=include_memory,
        include_checkpoints=include_checkpoints,
        allowlist_types=ALLOWLIST_ENTRY_TYPES,
        excluded_categories=EXCLUDED_CATEGORIES,
        excluded_detected=excluded_detected,
        entries=entries,
        limits={
            "max_members": DEFAULT_PORTABILITY_LIMITS.max_members,
            "max_member_bytes": DEFAULT_PORTABILITY_LIMITS.max_member_bytes,
            "max_total_bytes": DEFAULT_PORTABILITY_LIMITS.max_total_bytes,
            "max_ratio": DEFAULT_PORTABILITY_LIMITS.max_ratio,
        },
    )


def export_project_bundle(
    workspace: Path,
    archive_path: Path,
    *,
    include_memory: bool = False,
    include_checkpoints: bool = False,
    preview_only: bool = False,
    data_dir: Path | None = None,
) -> ProjectExportResult:
    root = workspace.resolve()
    dest = archive_path.expanduser().resolve()
    _assert_safe_dir_chain(dest.parent)
    if dest.exists() and is_link_or_reparse_point(dest):
        raise ProjectPortabilityError(
            "El destino del paquete exportado no puede ser un symlink.", code="unsafe_symlink"
        )

    blobs, excluded_detected = _build_export_blobs(
        root,
        include_memory=include_memory,
        include_checkpoints=include_checkpoints,
        data_dir=data_dir,
    )
    entries = tuple(
        PortableEntrySpec(
            path=path,
            kind=kind,
            sha256=_sha256_bytes(data),
            size_bytes=len(data),
        )
        for path, (kind, data) in sorted(blobs.items())
    )
    total_size = sum(entry.size_bytes for entry in entries)
    if len(entries) + 1 > DEFAULT_PORTABILITY_LIMITS.max_members:
        raise ProjectPortabilityError("Demasiados archivos para paquete portable.", code="limit_exceeded")
    if total_size > DEFAULT_PORTABILITY_LIMITS.max_total_bytes:
        raise ProjectPortabilityError("El paquete portable supera el tamano maximo.", code="limit_exceeded")

    manifest_payload = {
        "schema": PORTABILITY_SCHEMA,
        "schema_version": PORTABILITY_SCHEMA_VERSION,
        "exported_at": _now_utc(),
        "include_memory": include_memory,
        "include_checkpoints": include_checkpoints,
        "allowlist_types": list(ALLOWLIST_ENTRY_TYPES),
        "excluded_categories": list(EXCLUDED_CATEGORIES),
        "entries": [entry.to_dict() for entry in entries],
        "limits": {
            "max_members": DEFAULT_PORTABILITY_LIMITS.max_members,
            "max_member_bytes": DEFAULT_PORTABILITY_LIMITS.max_member_bytes,
            "max_total_bytes": DEFAULT_PORTABILITY_LIMITS.max_total_bytes,
            "max_ratio": DEFAULT_PORTABILITY_LIMITS.max_ratio,
        },
        "interoperable_scope": INTEROPERABLE_SUBSET_SCOPE,
    }
    manifest_bytes = _json_bytes(manifest_payload)
    manifest_hash = _sha256_bytes(manifest_bytes)

    if preview_only:
        return ProjectExportResult(
            schema=PORTABILITY_SCHEMA,
            schema_version=PORTABILITY_SCHEMA_VERSION,
            archive_path=str(dest),
            preview_only=True,
            include_memory=include_memory,
            include_checkpoints=include_checkpoints,
            entries=entries,
            excluded_categories=EXCLUDED_CATEGORIES,
            excluded_detected=excluded_detected,
            manifest_sha256=manifest_hash,
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".nexo-export-", suffix=".zip", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("manifest.json", manifest_bytes)
            for path, (_kind, raw) in sorted(blobs.items()):
                bundle.writestr(path, raw)
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return ProjectExportResult(
        schema=PORTABILITY_SCHEMA,
        schema_version=PORTABILITY_SCHEMA_VERSION,
        archive_path=str(dest),
        preview_only=False,
        include_memory=include_memory,
        include_checkpoints=include_checkpoints,
        entries=entries,
        excluded_categories=EXCLUDED_CATEGORIES,
        excluded_detected=excluded_detected,
        manifest_sha256=manifest_hash,
    )


def _validate_archive_and_read_verified(
    archive_path: Path,
    *,
    limits: ZipExtractionLimits,
) -> tuple[dict[str, object], dict[str, tuple[str, bytes]]]:
    src = archive_path.expanduser().resolve()
    if not src.is_file() or is_link_or_reparse_point(src):
        raise ProjectPortabilityError("El archivo de paquete portable no existe o es invalido.", code="missing_archive")
    _assert_safe_dir_chain(src.parent)

    archive_bytes = src.stat().st_size
    if archive_bytes > limits.max_total_bytes:
        raise ProjectPortabilityError("El archivo comprimido supera el limite permitido.", code="limit_exceeded")

    try:
        with zipfile.ZipFile(src, mode="r") as bundle:
            members = bundle.infolist()
            for info in members:
                if _is_zip_symlink(info):
                    raise ProjectPortabilityError(
                        f"El paquete contiene un enlace simbolico no permitido: {info.filename}",
                        code="unsafe_symlink",
                    )
                if not info.is_dir():
                    safe_archive_member(info.filename)
                    if Path(info.filename).suffix.lower() in _FORBIDDEN_FILE_SUFFIXES:
                        raise ProjectPortabilityError(
                            f"Extension prohibida en paquete portable: {info.filename}",
                            code="disallowed_entry",
                        )
            verify_zip_archive_bounds(bundle, members, limits=limits, archive_bytes=archive_bytes)

            member_map = {info.filename.replace("\\", "/"): info for info in members if not info.is_dir()}
            if "manifest.json" not in member_map:
                raise ProjectPortabilityError("Falta manifest.json en el paquete.", code="invalid_manifest")
            manifest_raw = read_zip_member_bounded(
                bundle,
                member_map["manifest.json"],
                max_bytes=limits.max_member_bytes,
                max_ratio=limits.max_ratio,
                archive_bytes=archive_bytes,
            )
            try:
                manifest = json.loads(manifest_raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ProjectPortabilityError("manifest.json invalido o corrupto.", code="invalid_manifest") from exc

            if not isinstance(manifest, dict) or manifest.get("schema") != PORTABILITY_SCHEMA:
                raise ProjectPortabilityError("Version o esquema de manifiesto no soportado.", code="invalid_schema")
            if int(manifest.get("schema_version", 0) or 0) != PORTABILITY_SCHEMA_VERSION:
                raise ProjectPortabilityError("schema_version no soportado.", code="invalid_schema")

            raw_entries = manifest.get("entries")
            if not isinstance(raw_entries, list) or not raw_entries:
                raise ProjectPortabilityError("Manifiesto sin entries validas.", code="invalid_manifest")

            declared_paths: set[str] = {"manifest.json"}
            verified: dict[str, tuple[str, bytes]] = {}
            for entry in raw_entries:
                if not isinstance(entry, dict):
                    raise ProjectPortabilityError("Entrada de manifiesto invalida.", code="invalid_manifest")
                rel = str(entry.get("path", "")).replace("\\", "/")
                kind = str(entry.get("kind", "")).strip()
                expected_sha = str(entry.get("sha256", "")).strip().lower()
                safe_archive_member(rel)
                if kind not in ALLOWLIST_ENTRY_TYPES:
                    raise ProjectPortabilityError(f"Tipo de entrada no permitido: {kind}", code="disallowed_entry")
                if rel in verified or rel == "manifest.json":
                    raise ProjectPortabilityError(f"Entrada duplicada o reservada: {rel}", code="invalid_manifest")
                if rel not in member_map:
                    raise ProjectPortabilityError(f"Falta miembro declarado en ZIP: {rel}", code="missing_member")
                raw_bytes = read_zip_member_bounded(
                    bundle,
                    member_map[rel],
                    max_bytes=limits.max_member_bytes,
                    max_ratio=limits.max_ratio,
                    archive_bytes=archive_bytes,
                )
                actual_sha = _sha256_bytes(raw_bytes)
                if not expected_sha or actual_sha != expected_sha:
                    raise ProjectPortabilityError(
                        f"Hash SHA-256 invalido para {rel}.",
                        code="hash_mismatch",
                    )
                declared_paths.add(rel)
                verified[rel] = (kind, raw_bytes)

            extra = sorted(set(member_map) - declared_paths)
            if extra:
                raise ProjectPortabilityError(
                    f"Miembros no declarados en el manifiesto: {', '.join(extra)}",
                    code="undeclared_member",
                )
    except ProjectPortabilityError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ProjectPortabilityError(f"Paquete portable invalido: {exc}", code="invalid_archive") from exc

    return manifest, verified


def _check_clean_or_allowed(target: Path, *, allow_existing: bool) -> bool:
    if not target.exists():
        return True
    if is_link_or_reparse_point(target):
        raise ProjectPortabilityError("El directorio destino no puede ser un symlink.", code="unsafe_symlink")
    if not target.is_dir():
        raise ProjectPortabilityError("El destino debe ser un directorio.", code="invalid_target")
    existing = [p for p in target.iterdir() if p.name not in {".git"}]
    if existing and not allow_existing:
        raise ProjectPortabilityError(
            "El destino no esta limpio; usa un directorio vacio o --allow-existing.",
            code="dirty_destination",
        )
    return not bool(existing)


def import_project_bundle(
    archive_path: Path,
    target_workspace: Path,
    *,
    preview_only: bool = False,
    allow_existing: bool = False,
    data_dir: Path | None = None,
    _pre_activate_hook: Callable[[Path], None] | None = None,
) -> ProjectImportResult:
    target = target_workspace.expanduser().resolve()
    _assert_safe_dir_chain(target.parent)
    manifest, verified = _validate_archive_and_read_verified(archive_path, limits=DEFAULT_PORTABILITY_LIMITS)

    # Validar antes de activar que no viajan aprobaciones pendientes ni credenciales ni automatic mode
    reauth_items: list[dict[str, object]] = []
    memory_items: list[dict[str, object]] = []
    checkpoint_items: list[dict[str, object]] = []
    pending_approvals_seen = 0

    for rel, (kind, raw) in verified.items():
        if kind in {"hooks_refs", "skills_refs", "portable_memory", "portable_checkpoints", "preferences", "metadata"}:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ProjectPortabilityError(f"JSON invalido en {rel}.", code="invalid_payload") from exc
            if not isinstance(parsed, dict):
                raise ProjectPortabilityError(f"Objeto JSON esperado en {rel}.", code="invalid_payload")
            if "pending_approvals" in parsed or "egress_grants" in parsed or "credentials" in parsed:
                pending_approvals_seen += len(parsed.get("pending_approvals") or ())
                raise ProjectPortabilityError(
                    f"Contenido prohibido de autoridad o credenciales en {rel}.",
                    code="forbidden_authority",
                )
            if kind == "hooks_refs":
                for hook in parsed.get("hooks", []):
                    if isinstance(hook, dict):
                        reauth_items.append(
                            {
                                "type": "hook",
                                "id": str(hook.get("hook_id", "")),
                                "event": str(hook.get("event", "")),
                                "sha256": str(hook.get("sha256", "")),
                                "approved": False,
                                "reauthorization_required": True,
                            }
                        )
            elif kind == "skills_refs":
                for skill in parsed.get("skills", []):
                    if isinstance(skill, dict):
                        reauth_items.append(
                            {
                                "type": "skill",
                                "id": str(skill.get("skill_id", "")),
                                "sha256": str(skill.get("manifest_sha256", "")),
                                "approved": False,
                                "reauthorization_required": True,
                            }
                        )
            elif kind == "portable_memory":
                for item in parsed.get("failure_patterns", []):
                    if isinstance(item, dict):
                        memory_items.append(dict(item))
            elif kind == "portable_checkpoints":
                for item in parsed.get("checkpoints", []):
                    if isinstance(item, dict):
                        checkpoint_items.append(dict(item))

    enforced_policy: dict[str, object] = {
        "privacy_mode": "local_only",
        "allow_cloud_fallback": False,
        "permission_mode": "ask",
        "hooks_approved_by_default": False,
    }

    if preview_only:
        return ProjectImportResult(
            schema=PORTABILITY_SCHEMA,
            schema_version=PORTABILITY_SCHEMA_VERSION,
            target_workspace=str(target),
            preview_only=True,
            imported_entries=tuple(sorted(verified)),
            enforced_policy=enforced_policy,
            reauthorization_required=tuple(reauth_items),
            pending_approvals_count=pending_approvals_seen,
            imported_memory_count=len(memory_items),
            imported_checkpoints_count=len(checkpoint_items),
            rollback_verified=True,
        )

    was_clean = _check_clean_or_allowed(target, allow_existing=allow_existing)
    del was_clean
    target.mkdir(parents=True, exist_ok=True)
    resolved_data = (data_dir.resolve() if data_dir is not None else workspace_data_dir(target)).resolve()
    _assert_safe_dir_chain(resolved_data)

    # Respaldo atomico previo de los destinos potencialmente sobreescritos para rollback completo ante fallo.
    staging_root = Path(tempfile.mkdtemp(prefix=".nexo-import-stage-", dir=str(target.parent)))
    backup_root = Path(tempfile.mkdtemp(prefix=".nexo-import-bak-", dir=str(target.parent)))
    touched_destinations: list[tuple[Path, Path | None]] = []
    try:
        # 1. Preparar todas las escrituras en staging antes de tocar destino real.
        stage_workspace = staging_root / "workspace"
        stage_data = staging_root / "data"
        stage_portability = stage_data / "portability"
        stage_workspace.mkdir(parents=True, exist_ok=True)
        stage_portability.mkdir(parents=True, exist_ok=True)

        if "instructions/NEXO.md" in verified:
            dest_md = target / "NEXO.md"
            stage_md = stage_workspace / "NEXO.md"
            stage_md.write_bytes(verified["instructions/NEXO.md"][1])
            touched_destinations.append((dest_md, stage_md))

        for rel, (kind, raw) in verified.items():
            if kind == "instructions" and rel.startswith("instructions/rules/"):
                rule_name = Path(rel).name
                stage_rule = stage_workspace / ".nexo" / "rules" / rule_name
                stage_rule.parent.mkdir(parents=True, exist_ok=True)
                stage_rule.write_bytes(raw)
                touched_destinations.append((target / ".nexo" / "rules" / rule_name, stage_rule))

        stage_manifest = stage_portability / "imported_manifest.json"
        stage_manifest.write_bytes(_json_bytes(manifest))
        touched_destinations.append((resolved_data / "portability" / "imported_manifest.json", stage_manifest))

        stage_policy = stage_portability / "preferences.json"
        stage_policy.write_bytes(_json_bytes(enforced_policy))
        touched_destinations.append((resolved_data / "portability" / "preferences.json", stage_policy))

        stage_reauth = stage_portability / "pending_reauthorization.json"
        stage_reauth.write_bytes(_json_bytes({"reauthorization_required": reauth_items, "pending_approvals": []}))
        touched_destinations.append((resolved_data / "portability" / "pending_reauthorization.json", stage_reauth))

        if memory_items:
            stage_mem_meta = stage_portability / "imported_memory.json"
            stage_mem_meta.write_bytes(_json_bytes({"failure_patterns": memory_items}))
            touched_destinations.append((resolved_data / "portability" / "imported_memory.json", stage_mem_meta))

        if checkpoint_items:
            stage_cp_meta = stage_portability / "imported_checkpoints.json"
            stage_cp_meta.write_bytes(_json_bytes({"checkpoints": checkpoint_items}))
            touched_destinations.append((resolved_data / "portability" / "imported_checkpoints.json", stage_cp_meta))

        # 2. Crear backups previos de cualquier destino existente antes de activar.
        rollback_map: list[tuple[Path, Path | None]] = []
        for dest, _src in touched_destinations:
            if dest.exists():
                if is_link_or_reparse_point(dest):
                    raise ProjectPortabilityError(f"Destino es symlink: {dest}", code="unsafe_symlink")
                rel_key = hashlib.sha256(str(dest).encode("utf-8")).hexdigest()[:16]
                bak = backup_root / f"{rel_key}-{dest.name}"
                shutil.copy2(dest, bak)
                rollback_map.append((dest, bak))
            else:
                rollback_map.append((dest, None))

        try:
            # 3. Activar en destino + memory/checkpoints reales con rollback completo en excepcion.
            for idx, (dest, src_file) in enumerate(touched_destinations):
                assert src_file is not None
                if _pre_activate_hook is not None and idx == len(touched_destinations) - 1:
                    _pre_activate_hook(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dest)
            if memory_items:
                op_mem = OperationalMemory.for_data_dir(resolved_data)
                for entry in memory_items:
                    op_mem.record_failure(
                        module_path=str(entry.get("module_path", "")),
                        error_signature=str(entry.get("error_signature", "")),
                        successful_fix_summary=str(entry.get("successful_fix_summary", "")),
                        source="portable_import",
                    )
        except Exception:
            for dest, bak in reversed(rollback_map):
                if bak is not None and bak.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bak, dest)
                else:
                    dest.unlink(missing_ok=True)
            raise
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
        shutil.rmtree(backup_root, ignore_errors=True)

    # Confirmar cero aprobaciones pendientes / cero hooks aprobados activos tras importar.
    return ProjectImportResult(
        schema=PORTABILITY_SCHEMA,
        schema_version=PORTABILITY_SCHEMA_VERSION,
        target_workspace=str(target),
        preview_only=False,
        imported_entries=tuple(sorted(verified)),
        enforced_policy=enforced_policy,
        reauthorization_required=tuple(reauth_items),
        pending_approvals_count=0,
        imported_memory_count=len(memory_items),
        imported_checkpoints_count=len(checkpoint_items),
        rollback_verified=True,
    )


def run_project_cli(args: list[str]) -> int:
    """CLI `nexo project [export|import]` con salidas JSON y texto seguras."""
    import argparse

    usage = (
        "Uso: nexo project export --out ARCHIVO.zip [--workspace DIR] [--data-root DIR] "
        "[--include-memory] [--include-checkpoints] [--preview] [--json]\n"
        "     nexo project import --archive ARCHIVO.zip [--workspace DIR] [--data-root DIR] "
        "[--allow-existing] [--preview] [--json]"
    )
    if not args or args[0] in {"-h", "--help"}:
        print(usage)
        return 0
    subcommand = args[0].strip().lower()
    as_json = "--json" in args
    if subcommand not in {"export", "import"}:
        err = f"Subcomando desconocido para nexo project: {args[0]}"
        if as_json:
            print(json.dumps({"schema": PORTABILITY_SCHEMA, "ok": False, "error": err}, ensure_ascii=False, indent=2))
        else:
            print(err)
            print(usage)
        return 2

    class _Parser(argparse.ArgumentParser):
        def error(self, message: str) -> None:  # type: ignore[override]
            raise ProjectPortabilityError(message, code="usage_error")

    parser = _Parser(prog=f"nexo project {subcommand}", add_help=False)
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--data-root", default="")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    if subcommand == "export":
        parser.add_argument("--out", required=True)
        parser.add_argument("--include-memory", action="store_true")
        parser.add_argument("--include-checkpoints", action="store_true")
    else:
        parser.add_argument("--archive", required=True)
        parser.add_argument("--allow-existing", action="store_true")

    try:
        ns = parser.parse_args(args[1:])
        workspace = Path(ns.workspace).expanduser().resolve()
        data_dir = Path(ns.data_root).expanduser().resolve() if ns.data_root else None
        if subcommand == "export":
            result = export_project_bundle(
                workspace,
                Path(ns.out),
                include_memory=bool(ns.include_memory),
                include_checkpoints=bool(ns.include_checkpoints),
                preview_only=bool(ns.preview),
                data_dir=data_dir,
            )
            payload = result.to_dict()
            if ns.as_json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                mode_label = "Vista previa de exportacion" if ns.preview else "Paquete exportado"
                print(f"{mode_label}: {result.archive_path} ({len(result.entries)} entradas)")
            return 0
        imp_result = import_project_bundle(
            Path(ns.archive),
            workspace,
            preview_only=bool(ns.preview),
            allow_existing=bool(ns.allow_existing),
            data_dir=data_dir,
        )
        imp_payload = imp_result.to_dict()
        if ns.as_json:
            print(json.dumps(imp_payload, ensure_ascii=False, indent=2))
        else:
            mode_label = "Vista previa de importacion" if ns.preview else "Proyecto importado"
            print(f"{mode_label}: {imp_result.target_workspace} ({len(imp_result.imported_entries)} entradas)")
        return 0
    except ProjectPortabilityError as exc:
        safe_msg = redact_known_secrets(str(exc), 400)
        if as_json:
            print(
                json.dumps(
                    {"schema": PORTABILITY_SCHEMA, "ok": False, "code": exc.code, "error": safe_msg},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"Error ({exc.code}): {safe_msg}")
        return 2 if exc.code == "usage_error" else 1
