"""Safe restoration overlay for attachment refs stripped by legacy state loading."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from nexo.conversation_attachments import AttachmentRef
from nexo.redaction import redact_sensitive_text
from nexo.storage import JsonlStore, _jsonl_lock_for, write_private_text

_STATE_MAX_MESSAGES = 80
_VALID_ROLES = {"system", "user", "assistant"}


def load_attachment_ref_overlay(
    state_file: Path,
    *,
    max_messages: int,
    conversation_id: str | None,
) -> tuple[tuple[AttachmentRef, ...], ...]:
    """Return refs aligned with ConversationMemory's filtered state messages.

    Content is intentionally ignored here: ProjectStateStore remains the sole
    sanitizer for role/content.  This helper restores only strict AttachmentRef
    objects from the same positions in the raw JSON.
    """

    try:
        payload = json.loads(Path(state_file).read_text(encoding="utf-8", errors="strict"))
    except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
        return ()
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return ()
    aligned: list[tuple[AttachmentRef, ...]] = []
    for item in payload["messages"][-_STATE_MAX_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).strip().lower()
        if role not in _VALID_ROLES:
            continue
        if role not in {"user", "assistant"}:
            continue
        refs = _parse_refs(item.get("attachment_refs"), conversation_id=conversation_id) if role == "user" else ()
        aligned.append(refs)
    return tuple(aligned[-max(0, int(max_messages)) :])


def refs_from_journal_row(
    row: dict[str, object],
    *,
    conversation_id: str | None,
) -> tuple[AttachmentRef, ...]:
    return _parse_refs(row.get("attachment_refs"), conversation_id=conversation_id)


def preserve_state_attachment_refs(
    state_file: Path,
    messages: Sequence[dict[str, object]],
) -> None:
    """Restore structural refs after the generic persistence redactor ran.

    The first state write remains the security boundary: all free text is already
    redacted.  This second atomic write replaces only strict AttachmentRef
    objects whose display names were already scrubbed during staging.
    """

    lock = _jsonl_lock_for(state_file)
    with lock:
        payload = json.loads(Path(state_file).read_text(encoding="utf-8", errors="strict"))
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
            raise ValueError("Estado persistido invalido al preservar attachment_refs")
        persisted_messages = payload["messages"]
        for persisted, source in zip(persisted_messages, messages, strict=False):
            if not isinstance(persisted, dict) or str(persisted.get("role", "")) != "user":
                continue
            refs = _parse_refs(source.get("attachment_refs"), conversation_id=None)
            if refs:
                persisted["attachment_refs"] = [_safe_ref_dict(ref) for ref in refs]
            else:
                persisted.pop("attachment_refs", None)
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        write_private_text(state_file, rendered, retries=3)


def append_journal_with_attachment_refs(
    store: JsonlStore,
    payload: dict[str, object],
    refs: Sequence[AttachmentRef],
) -> None:
    """Append through JsonlStore redaction, then restore only structural refs."""

    safe_refs = tuple(AttachmentRef.from_dict(ref.to_dict()) for ref in refs)
    lock = _jsonl_lock_for(store.file_path)
    with lock:
        store.append(payload)
        lines = store.file_path.read_text(encoding="utf-8", errors="strict").splitlines()
        if not lines:
            raise ValueError("Journal vacio despues de append")
        last = json.loads(lines[-1])
        if not isinstance(last, dict):
            raise ValueError("Entrada de journal invalida")
        last["attachment_refs"] = [_safe_ref_dict(ref) for ref in safe_refs]
        lines[-1] = json.dumps(last, ensure_ascii=False)
        write_private_text(store.file_path, "\n".join(lines) + "\n", retries=3)


def _parse_refs(value: object, *, conversation_id: str | None) -> tuple[AttachmentRef, ...]:
    if not isinstance(value, list):
        return ()
    refs: list[AttachmentRef] = []
    seen: set[str] = set()
    for item in value:
        try:
            ref = AttachmentRef.from_dict(item)
        except ValueError:
            continue
        if conversation_id and ref.conversation_id != conversation_id:
            continue
        if ref.attachment_id in seen:
            continue
        seen.add(ref.attachment_id)
        refs.append(ref)
    return tuple(refs)


def _safe_ref_dict(ref: AttachmentRef) -> dict[str, object]:
    payload = ref.to_dict()
    payload["display_name"] = redact_sensitive_text(ref.display_name)
    return AttachmentRef.from_dict(payload).to_dict()
