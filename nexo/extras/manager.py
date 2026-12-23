from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexo import __version__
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

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_PLATFORMS = frozenset({"windows", "macos", "linux", "any"})
_ARCHITECTURES = frozenset({"x64", "arm64", "any"})
_MANIFEST_READ_LIMIT = 1_048_576
DEFAULT_EXTRA_ZIP_LIMITS = ZipExtractionLimits(
    max_members=20_000,
    max_member_bytes=256 * 1024 * 1024,
    max_total_bytes=1_536 * 1024 * 1024,
    max_ratio=100,
)


def _platform_name() -> str:
    value = platform.system().lower()
    return {"darwin": "macos", "windows": "windows"}.get(value, value)


def _architecture_name() -> str:
    value = platform.machine().lower()
    if value in {"amd64", "x86_64", "x64"}:
        return "x64"
    if value in {"arm64", "aarch64"}:
        return "arm64"
    return value


def _safe_member(name: str) -> Path:
    return safe_archive_member(name)


# A12 (informe #25): el digest de arbol v1 concatenaba nombre con longitud y
# contenido SIN framing, de modo que el contenido de un archivo podia absorber
# la cabecera forjada del siguiente (mover el contenido de b.txt a a.txt y
# borrar b dejaba el mismo digest). v2 etiqueta el esquema y prefija el TAMANO
# del contenido: la serializacion deja de ser ambigua.
_DIGEST_SCHEME_V2 = b"nexo-tree-digest-v2\x00"


def _tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    digest.update(_DIGEST_SCHEME_V2)
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        size = path.stat().st_size
        digest.update(size.to_bytes(8, "big"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _tree_sha256_legacy(root: Path) -> str:
    """Digest v1 (sin framing de contenido): SOLO para migrar estados viejos."""
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class ExtraManifest:
    extra_id: str
    version: str
    core_version: str
    api_version: str
    description: str
    kind: str = "data"
    platforms: tuple[str, ...] = ("any",)
    architectures: tuple[str, ...] = ("any",)
    archive_sha256: str = ""
    trust_level: str = "declarative"

    @classmethod
    def from_object(cls, payload: object) -> ExtraManifest:
        if not isinstance(payload, dict):
            raise ValueError("manifest.json del extra debe ser un objeto")

        def values(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
            value = payload.get(key, default)
            if isinstance(value, str):
                return (value.strip(),) if value.strip() else default
            if isinstance(value, tuple):
                return tuple(str(item).strip().lower() for item in value if str(item).strip()) or default
            if not isinstance(value, list):
                raise ValueError(f"{key} debe ser una lista")
            return tuple(str(item).strip().lower() for item in value if str(item).strip()) or default

        manifest = cls(
            extra_id=str(payload.get("id", payload.get("extra_id", ""))).strip(),
            version=str(payload.get("version", "")).strip(),
            core_version=str(payload.get("core_version", "")).strip(),
            api_version=str(payload.get("api_version", "1")).strip() or "1",
            description=str(payload.get("description", "")).strip(),
            kind=str(payload.get("kind", "data")).strip().lower() or "data",
            platforms=values("platforms", ("any",)),
            architectures=values("architectures", ("any",)),
            archive_sha256=str(payload.get("archive_sha256", "")).strip().lower(),
            trust_level=str(payload.get("trust_level", "declarative")).strip().lower() or "declarative",
        )
        manifest.validate()
        return manifest

    def validate(self) -> None:
        if not _ID_RE.fullmatch(self.extra_id):
            raise ValueError("id de extra invalido")
        if not _VERSION_RE.fullmatch(self.version):
            raise ValueError("version de extra invalida")
        if self.core_version != __version__:
            raise ValueError(f"extra incompatible con el core {__version__}: core_version={self.core_version!r}")
        if not self.description:
            raise ValueError("manifest incompleto: falta description")
        if self.api_version not in {"1", "1.0", "1.0.0"}:
            raise ValueError("api_version de extra incompatible")
        if self.kind not in {"data", "adapter", "runtime"}:
            raise ValueError("kind de extra incompatible")
        if self.trust_level not in {"declarative", "adapter"}:
            raise ValueError("trust_level de extra incompatible")
        if not self.platforms or not set(self.platforms).issubset(_PLATFORMS):
            raise ValueError("platforms de extra incompatibles")
        if not self.architectures or not set(self.architectures).issubset(_ARCHITECTURES):
            raise ValueError("architectures de extra incompatibles")
        if self.archive_sha256 and not re.fullmatch(r"[0-9a-f]{64}", self.archive_sha256):
            raise ValueError("archive_sha256 invalido")

    def compatible(self) -> bool:
        return (_platform_name() in self.platforms or "any" in self.platforms) and (
            _architecture_name() in self.architectures or "any" in self.architectures
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.extra_id,
            "version": self.version,
            "core_version": self.core_version,
            "api_version": self.api_version,
            "description": self.description,
            "kind": self.kind,
            "platforms": list(self.platforms),
            "architectures": list(self.architectures),
            "archive_sha256": self.archive_sha256,
            "trust_level": self.trust_level,
        }


@dataclass(frozen=True)
class ExtraRecord:
    manifest: ExtraManifest
    root: Path
    tree_sha256: str
    archive_sha256: str = ""
    status: str = "installed"

    def to_dict(self, *, workspace: Path | None = None) -> dict[str, Any]:
        path = str(self.root)
        if workspace is not None:
            try:
                path = self.root.relative_to(workspace).as_posix()
            except ValueError:
                pass
        return {
            **self.manifest.to_dict(),
            "path": path,
            "tree_sha256": self.tree_sha256,
            "archive_sha256": self.archive_sha256,
            "status": self.status,
        }


def _read_manifest_bytes(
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
            max_bytes=_MANIFEST_READ_LIMIT,
            max_ratio=max_ratio,
            archive_bytes=resolved_bytes,
        )
    except ValueError as exc:
        if "tamano maximo por miembro" in str(exc):
            raise ValueError("manifest.json del extra demasiado grande") from exc
        raise


class ExtraManager:
    """Install and verify optional bundles without importing them."""

    def __init__(self, workspace_path: Path, *, limits: ZipExtractionLimits | None = None) -> None:
        self.workspace = Path(workspace_path).resolve()
        self.root = workspace_data_dir(self.workspace) / "extras"
        self.state_path = self.root / "installed.json"
        self.limits = limits or DEFAULT_EXTRA_ZIP_LIMITS

    def list_installed(self) -> tuple[ExtraRecord, ...]:
        records: list[ExtraRecord] = []
        state = self._read_state()
        migrated = False
        for raw in state:
            try:
                manifest = ExtraManifest.from_object(raw.get("manifest", {}))
                root = (self.root / manifest.extra_id / manifest.version).resolve()
                if not root.is_relative_to(self.root) or not root.is_dir():
                    raise ValueError("directorio del extra ausente")
                actual = _tree_sha256(root)
                stored = str(raw.get("tree_sha256", ""))
                status = "installed" if actual == stored else "tampered"
                if status == "tampered" and stored and _tree_sha256_legacy(root) == stored:
                    # Estado previo al digest v2: verificacion legacy valida ->
                    # se acepta y se re-escribe el estado con el digest v2 del
                    # arbol actual (migracion una sola vez, sin falsos
                    # "tampered" en instalaciones legitimas).
                    status = "installed"
                    raw["tree_sha256"] = actual
                    migrated = True
                records.append(
                    ExtraRecord(
                        manifest=manifest,
                        root=root,
                        tree_sha256=actual,
                        archive_sha256=str(raw.get("archive_sha256", "")),
                        status=status,
                    )
                )
            except (OSError, ValueError, TypeError):
                continue
        if migrated:
            self._write_state(state)
        return tuple(sorted(records, key=lambda item: (item.manifest.extra_id, item.manifest.version)))

    def install(
        self,
        archive_path: Path,
        *,
        expected_sha256: str = "",
        limits: ZipExtractionLimits | None = None,
    ) -> ExtraRecord:
        archive = Path(archive_path).resolve()
        if not archive.is_file() or archive.suffix.lower() != ".zip":
            raise ValueError("el extra debe ser un archivo .zip existente")
        active_limits = limits or self.limits
        with archive_snapshot(archive) as (verified_archive, archive_digest):
            expected = str(expected_sha256 or "").strip().lower()
            if expected and not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise ValueError("expected_sha256 invalido")
            if expected and archive_digest != expected:
                raise ValueError("el checksum del extra no coincide con el esperado")
            with zipfile.ZipFile(verified_archive) as bundle:
                members = bundle.infolist()
                validate_zip_member_count(members, active_limits)
                archive_bytes = zip_stream_size(bundle)
                manifest_info = next((item for item in members if item.filename == "manifest.json"), None)
                if manifest_info is None:
                    raise ValueError("el extra no contiene manifest.json en la raiz")
                manifest = ExtraManifest.from_object(
                    json.loads(
                        _read_manifest_bytes(
                            bundle,
                            manifest_info,
                            max_ratio=active_limits.max_ratio,
                            archive_bytes=archive_bytes,
                        ).decode("utf-8")
                    )
                )
                if manifest.archive_sha256:
                    raise ValueError("archive_sha256 debe declararse en un manifiesto externo al ZIP")
                if not manifest.compatible():
                    raise ValueError("el extra no es compatible con esta plataforma o arquitectura")
                safe_members = [_safe_member(item.filename) for item in members]
                if len(set(safe_members)) != len(safe_members):
                    raise ValueError("el extra contiene rutas duplicadas")
                target = (self.root / manifest.extra_id / manifest.version).resolve()
                if not target.is_relative_to(self.root):
                    raise ValueError("destino del extra invalido")
                if target.exists():
                    raise FileExistsError(f"el extra ya esta instalado: {manifest.extra_id} {manifest.version}")
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = Path(tempfile.mkdtemp(prefix="extra-", dir=target.parent))
                try:
                    archive_bytes = zip_stream_size(bundle)
                    total_written = 0
                    for info, safe_name in zip(members, safe_members):
                        if info.is_dir():
                            (temporary / safe_name).mkdir(parents=True, exist_ok=True)
                            continue
                        mode = (info.external_attr >> 16) & 0o170000
                        if mode == 0o120000:
                            raise ValueError("el extra no puede contener enlaces simbolicos")
                        destination = temporary / safe_name
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        total_written += copy_zip_member_bounded(
                            bundle,
                            info,
                            destination,
                            limits=active_limits,
                            total_written=total_written,
                            archive_bytes=archive_bytes,
                        )
                    os.replace(temporary, target)
                except Exception:
                    shutil.rmtree(temporary, ignore_errors=True)
                    try:
                        target.parent.rmdir()
                    except OSError:
                        pass
                    raise
            record = ExtraRecord(
                manifest=manifest, root=target, tree_sha256=_tree_sha256(target), archive_sha256=archive_digest
            )
            state = [item for item in self._read_state() if item.get("manifest", {}).get("id") != manifest.extra_id]
            state.append(
                {"manifest": manifest.to_dict(), "tree_sha256": record.tree_sha256, "archive_sha256": archive_digest}
            )
            self._write_state(state)
            return record

    def verify(self, extra_id: str) -> ExtraRecord:
        for record in self.list_installed():
            if record.manifest.extra_id == extra_id:
                if record.status != "installed":
                    raise ValueError(f"integridad comprometida para el extra {extra_id}")
                return record
        raise KeyError(f"extra no instalado: {extra_id}")

    def remove(self, extra_id: str) -> None:
        matches = [item for item in self.list_installed() if item.manifest.extra_id == extra_id]
        if not matches:
            raise KeyError(f"extra no instalado: {extra_id}")
        for record in matches:
            shutil.rmtree(record.root)
            parent = record.root.parent
            try:
                parent.rmdir()
            except OSError:
                pass
        self._write_state([item for item in self._read_state() if item.get("manifest", {}).get("id") != extra_id])

    def rollback(self, extra_id: str) -> None:
        """Revert an optional bundle installation transaction.

        Extras are immutable once installed.  Rolling one back therefore means
        removing the verified version and its state record; a later version can
        only be restored through a new explicit, checksum-verified install.
        """

        self.remove(extra_id)

    def _read_state(self) -> list[dict[str, Any]]:
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return []
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []

    def _write_state(self, records: list[dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="installed-", suffix=".json", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(records, handle, ensure_ascii=True, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.state_path)
        finally:
            Path(temporary).unlink(missing_ok=True)
