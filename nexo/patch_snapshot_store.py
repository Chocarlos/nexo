"""Persistencia de snapshots reversibles de patches para restore gated (GAP-NEXO-004).

`RepoPatcher.snapshot()` ya calcula un pre-image byte-exacto de los archivos
tocados por un patch; `RepoPatcher.restore()` ya es el primitivo de reverse-apply
fence-safe. Lo unico que faltaba para un restore real desde un checkpoint era
PERSISTIR ese snapshot, ligado al `patch_id` del PatchRecord.

Decision de seguridad (importante): un pre-image es contenido byte-exacto del
workspace y PUEDE contener secretos. Nexo nunca persiste contenido crudo en sus
stores observables (logs/reports/memoria/contexto se redactan). Por eso este
store es OPT-IN (`NEXO_PATCH_SNAPSHOTS=1`, default OFF). Cuando esta habilitado:
- vive SOLO en el data dir local (mismo limite de confianza que el workspace, al
  lado de `patch_records/`), nunca se egresa ni se renderiza en UI/reports/MCP;
- el handler de restore devuelve solo rutas/estado, jamas contenido;
- los blobs son content-addressable (sha256) y se verifican al leer (anti-corrupcion).

Con el flag OFF (default) el restore persistente no esta disponible (honesto); el
rollback in-memory del ultimo patch (rollback_patch) sigue funcionando.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from nexo.patcher import PatchSnapshot, SnapshotEntry
from nexo.storage import harden_directory, write_private_text

_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_PATCH_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def patch_snapshots_enabled() -> bool:
    """True si la persistencia de snapshots para restore esta habilitada (opt-in)."""
    return os.getenv("NEXO_PATCH_SNAPSHOTS", "").strip().lower() in {"1", "true", "yes", "on"}


def _content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class PatchSnapshotStore:
    """Almacen content-addressable de pre-images de patch, keyed por patch_id.

    Layout bajo ``<data_dir>/patch_records/snapshots/``:
    - ``blobs/<sha256>`` : contenido pre-image byte-exacto (dedup entre patches).
    - ``<patch_id>.json`` : manifiesto {patch_id, entries:[{path, existed, sha256}]}.
    """

    def __init__(self, data_dir: Path) -> None:
        self.base_dir = Path(data_dir) / "patch_records" / "snapshots"
        self.blobs_dir = self.base_dir / "blobs"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        # NX-17: los pre-images byte-exactos PUEDEN contener secretos; el store
        # debe estar al menos tan protegido como credentials.py. Restringe los
        # directorios al owner (0o700, best-effort POSIX; no-op Windows).
        harden_directory(self.base_dir)
        harden_directory(self.blobs_dir)

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> PatchSnapshotStore:
        return cls(data_dir)

    def _manifest_path(self, patch_id: str) -> Path:
        if not _PATCH_ID_RE.match(str(patch_id or "")):
            raise ValueError("patch_id invalido para snapshot store")
        return self.base_dir / f"{patch_id}.json"

    def _blob_path(self, sha: str) -> Path:
        if not _HEX_RE.match(str(sha or "")):
            raise ValueError("nombre de blob de snapshot invalido")
        return self.blobs_dir / sha

    def put(self, patch_id: str, snapshot: PatchSnapshot) -> None:
        manifest_path = self._manifest_path(patch_id)
        entries: list[dict[str, object]] = []
        for entry in snapshot.entries:
            sha = ""
            if entry.existed:
                sha = _content_sha256(entry.content)
                blob = self._blob_path(sha)
                if not blob.exists():
                    # 0o600 owner-only. Escritura directa (atomic=False): el blob
                    # es content-addressable e inmutable y se verifica por sha al
                    # leer; el sufijo temporal desbordaria MAX_PATH en Windows.
                    write_private_text(blob, entry.content, atomic=False, newline="")
            entries.append({"path": entry.path, "existed": bool(entry.existed), "sha256": sha})
        payload = {
            "patch_id": str(patch_id),
            "entries": entries,
            "preserve_line_endings": snapshot.preserve_line_endings,
        }
        write_private_text(manifest_path, json.dumps(payload, ensure_ascii=False, sort_keys=True))

    def has(self, patch_id: str) -> bool:
        try:
            return self._manifest_path(patch_id).exists()
        except ValueError:
            return False

    def get(self, patch_id: str) -> PatchSnapshot | None:
        try:
            manifest_path = self._manifest_path(patch_id)
        except ValueError:
            return None
        if not manifest_path.exists():
            return None
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError, ValueError):
            return None
        raw_entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(raw_entries, list):
            return None
        entries: list[SnapshotEntry] = []
        for raw in raw_entries:
            if not isinstance(raw, dict):
                return None
            path = str(raw.get("path", ""))
            existed = bool(raw.get("existed", False))
            content = ""
            if existed:
                sha = str(raw.get("sha256", ""))
                try:
                    blob = self._blob_path(sha)
                except ValueError:
                    return None
                if not blob.exists():
                    return None
                try:
                    content = blob.read_bytes().decode("utf-8")
                    if _content_sha256(content) != sha:
                        # Compatibilidad con blobs históricos escritos con traducción de newline.
                        content = blob.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    return None
                if _content_sha256(content) != sha:
                    return None
            entries.append(SnapshotEntry(path=path, existed=existed, content=content))
        return PatchSnapshot(
            entries=tuple(entries),
            preserve_line_endings=payload.get("preserve_line_endings") is True,
        )
