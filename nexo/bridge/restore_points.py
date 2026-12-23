"""Indice privado por conversacion; solo metadatos redactados, nunca pre-images."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from nexo.redaction import redact_before_persist
from nexo.storage import write_private_text

MAX_POINTS = 64
MAX_BYTES = 8 * 1024 * 1024
_FILE = "restore-points.json"
_ID = re.compile(r"[A-Za-z0-9_-]{1,120}\Z")


def _location(engine: Any, conversation_id: str) -> tuple[Path, str] | None:
    store = getattr(engine, "conversation_scope_store", None)
    profile = getattr(getattr(engine, "project_context", None), "profile", None)
    if store is None or profile is None:
        return None
    directory = Path(store.conversation_dir(conversation_id))
    root = Path(store.data_root).resolve()
    resolved = directory.resolve()
    if not resolved.is_relative_to(root) or resolved != directory.absolute() or not directory.is_dir():
        raise ValueError("Indice de restauracion fuera del almacenamiento privado")
    path = directory / _FILE
    if path.is_symlink() or path.resolve().parent != resolved:
        raise ValueError("Indice de restauracion no es un archivo privado")
    return path, str(Path(profile.root_path).resolve())


def load_restore_points(engine: Any, conversation_id: str) -> dict[str, Any]:
    try:
        location = _location(engine, conversation_id)
        if location is None:
            return {}
        path, root = location
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return {}
        raw = path.read_bytes()
        if len(raw) > MAX_BYTES:
            return {}
        payload = json.loads(raw)
        if (
            not isinstance(payload, dict)
            or payload.get("version") != 1
            or payload.get("conversation_id") != conversation_id
            or payload.get("root") != root
        ):
            return {}
        entries = payload.get("entries")
        patcher = getattr(engine, "patcher", None)
        records = getattr(patcher, "record_store", None)
        snapshots = getattr(patcher, "snapshot_store", None)
        if not isinstance(entries, dict) or len(entries) > MAX_POINTS or records is None:
            return {}
        restored = {}
        for patch_id, entry in entries.items():
            if not _ID.fullmatch(patch_id) or not isinstance(entry, dict):
                continue
            details, turn_id = entry.get("details"), entry.get("turn_id")
            if (
                not isinstance(details, dict)
                or details.get("patch_id") != patch_id
                or not isinstance(turn_id, str)
                or not _ID.fullmatch(turn_id)
            ):
                continue
            record = records.get(patch_id)
            if record is None:
                continue
            details = dict(details)
            has = getattr(snapshots, "has", None)
            has_snapshot = callable(has) and has(patch_id)
            details["rollback_available"] = bool(record.rollback_available and has_snapshot)
            restored[patch_id] = {"turn_id": turn_id, "details": details}
        return restored
    except (OSError, ValueError, TypeError, KeyError):
        # Metadata corrupta no concede ownership ni impide iniciar el sidecar.
        return {}


def save_restore_points(engine: Any, conversation_id: str, entries: dict[str, Any]) -> None:
    location = _location(engine, conversation_id)
    if location is None:
        return
    path, root = location
    bounded = dict(list(entries.items())[-MAX_POINTS:])
    while True:
        payload = {
            "version": 1,
            "root": root,
            "conversation_id": conversation_id,
            "entries": redact_before_persist(bounded),
        }
        rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(rendered.encode("utf-8")) <= MAX_BYTES:
            break
        if not bounded:
            raise ValueError("Indice de restauracion demasiado grande")
        bounded.pop(next(iter(bounded)))
    write_private_text(path, rendered, retries=3)
