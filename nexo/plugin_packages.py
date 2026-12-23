"""Plugins locales gestionados: instalar no importa codigo ni concede activacion."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unicodedata
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nexo.archive_paths import read_zip_member_bounded, safe_archive_member, zip_stream_size
from nexo.data_paths import workspace_data_dir
from nexo.storage import harden_directory, write_private_text

MAX_PLUGIN_BYTES = 512 * 1024
MAX_PLUGIN_ARCHIVE_BYTES = 2 * 1024 * 1024
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
Validator = Callable[[Path], Any]


def _id(name: str) -> str:
    raw = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    value = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("._-")[:64]
    if not _ID.fullmatch(value) or re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", value):
        raise ValueError("Nombre de plugin no admitido")
    return value


class PluginPackages:
    def __init__(self, workspace: Path) -> None:
        self.data_root = workspace_data_dir(workspace.resolve()).resolve()
        self.root = self.data_root / "plugins"
        self.state_path = self.root / "installed.json"

    def _check(self) -> None:
        if (
            self.root.is_symlink()
            or not self.root.resolve().is_relative_to(self.data_root)
            or self.state_path.is_symlink()
            or not self.state_path.resolve().is_relative_to(self.root.resolve())
        ):
            raise ValueError("Almacen de plugins fuera del directorio gestionado")

    def target(self, item_id: str) -> Path:
        if _id(item_id) != item_id:
            raise ValueError("Id de plugin invalido")
        self._check()
        target = self.root / f"{item_id}.py"
        if target.is_symlink() or target.resolve().parent != self.root.resolve():
            raise ValueError("Plugin fuera del directorio gestionado")
        return target

    def entries(self) -> dict[str, dict[str, Any]]:
        self._check()
        if not self.state_path.exists():
            return {}
        if self.state_path.stat().st_size > 256 * 1024:
            raise ValueError("Estado de plugins demasiado grande")
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        rows = payload.get("entries") if isinstance(payload, dict) and payload.get("version") == 1 else None
        if not isinstance(rows, dict) or len(rows) > 128:
            raise ValueError("Estado de plugins invalido")
        result = {}
        for key, value in rows.items():
            if (
                _id(key) != key
                or not isinstance(value, dict)
                or type(value.get("enabled")) is not bool
                or not isinstance(value.get("sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", value["sha256"])
            ):
                raise ValueError("Consentimiento de plugin invalido")
            result[key] = value
        return result

    def _save(self, entries: dict[str, dict[str, Any]]) -> None:
        self._check()
        harden_directory(self.root)
        write_private_text(
            self.state_path, json.dumps({"version": 1, "entries": entries}, ensure_ascii=False), retries=3
        )

    @staticmethod
    def _bundle(archive: Path, validate: Validator) -> tuple[Any, str, int]:
        if archive.stat().st_size > MAX_PLUGIN_ARCHIVE_BYTES:
            raise ValueError("ZIP de plugin demasiado grande")
        with zipfile.ZipFile(archive) as bundle:
            members = bundle.infolist()
            names = [safe_archive_member(m.filename).as_posix() for m in members]
            if not members or len(members) > 8 or len({n.casefold() for n in names}) != len(names):
                raise ValueError("Paquete de plugin fuera de limites")
            if any(m.is_dir() or (m.external_attr >> 16) & 0o170000 == 0o120000 or m.flag_bits & 1 for m in members):
                raise ValueError("Plugin con enlaces, directorios o cifrado")
            sources = [n for n in names if n.endswith(".py") and "/" not in n]
            if len(sources) != 1 or not set(names) <= {sources[0], "README.md", "LICENSE", "LICENSE.txt"}:
                raise ValueError("El ZIP requiere un solo modulo Python con MANIFEST literal")
            archive_bytes = zip_stream_size(bundle)
            total_written = 0
            raw: bytes | None = None
            for member, name in zip(members, names):
                data = read_zip_member_bounded(
                    bundle,
                    member,
                    max_bytes=MAX_PLUGIN_BYTES,
                    max_ratio=100,
                    total_written=total_written,
                    max_total_bytes=MAX_PLUGIN_BYTES,
                    archive_bytes=archive_bytes,
                )
                total_written += len(data)
                if name == sources[0]:
                    raw = data
            assert raw is not None
        with tempfile.TemporaryDirectory(prefix="nexo-plugin-validate-") as directory:
            path = Path(directory) / "plugin.py"
            path.write_bytes(raw)
            source = validate(path)
        return source, _id(source.manifest.name), len(members)

    def preview(self, archive: Path, validate: Validator) -> dict[str, Any]:
        source, item_id, count = self._bundle(archive, validate)
        return {
            "item_id": item_id,
            "name": source.manifest.name,
            "version": source.manifest.version,
            "file_count": count,
            "tools": list(source.manifest.commands),
            "trust_level": "trusted_python",
        }

    def install(self, archive: Path, *, expected_sha256: str, validate: Validator) -> None:
        if hashlib.sha256(archive.read_bytes()).hexdigest() != expected_sha256:
            raise ValueError("El ZIP de plugin cambio")
        source, item_id, _ = self._bundle(archive, validate)
        entries = self.entries()
        target = self.target(item_id)
        if target.exists() or item_id in entries or len(entries) >= 128:
            raise ValueError("Plugin ya instalado o limite alcanzado")
        harden_directory(self.root)
        write_private_text(target, source.source_text, retries=3)
        entries[item_id] = {
            "enabled": False,
            "sha256": source.source_hash,
            "name": source.manifest.name,
            "version": source.manifest.version,
        }
        self._save(entries)

    def info(self, item_id: str, validate: Validator) -> dict[str, Any]:
        entry = self.entries().get(item_id)
        if entry is None:
            raise ValueError("Plugin no instalado")
        path = self.target(item_id)
        source = validate(path)
        return {
            "item_id": item_id,
            "name": source.manifest.name,
            "version": source.manifest.version,
            "digest_sha256": source.source_hash,
            "trust_level": "trusted_python",
            "tools": list(source.manifest.commands),
            "path": path,
        }

    def set_enabled(self, item_id: str, enabled: bool, expected_digest: str, validate: Validator) -> None:
        info = self.info(item_id, validate)
        if info["digest_sha256"] != expected_digest or type(enabled) is not bool:
            raise ValueError("El plugin cambio desde la aprobacion")
        entries = self.entries()
        entries[item_id] = {
            "enabled": enabled,
            "sha256": expected_digest,
            "name": info["name"],
            "version": info["version"],
        }
        self._save(entries)

    def remove(self, item_id: str) -> None:
        entries = self.entries()
        if item_id not in entries:
            raise ValueError("Plugin no instalado")
        self.target(item_id).unlink(missing_ok=True)
        entries.pop(item_id)
        self._save(entries)

    def approved_digest(self, path: Path) -> str | None:
        lexical = path.absolute()
        if not lexical.is_relative_to(self.root.absolute()) and not path.resolve().is_relative_to(self.root.resolve()):
            return None
        self.target(path.stem)  # Rechaza enlaces antes de resolver autoridad.
        if path.parent.resolve() != self.root.resolve():
            raise ValueError("Ruta de plugin gestionado invalida")
        entry = self.entries().get(path.stem)
        if entry is None or not entry["enabled"]:
            raise ValueError("Plugin gestionado desactivado")
        return str(entry["sha256"])
