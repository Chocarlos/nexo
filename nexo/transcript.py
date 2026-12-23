"""Durable, paginated product history; never a source of model instructions."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import uuid4

from nexo.conversation_attachments import AttachmentRef
from nexo.conversation_paths import is_link_or_reparse_point
from nexo.credentials import scrub_secret_arguments
from nexo.redaction import redact_sensitive_text
from nexo.storage import _jsonl_lock_for
from nexo.turn_history import safe_turn_trace, valid_trace_turn_id

MAX_TRANSCRIPT_MESSAGES = 10_000
MAX_HISTORY_PAGE_MESSAGES = 50
MAX_HISTORY_PAGE_BYTES = 512 * 1024
MAX_HISTORY_CONTENT_CHARS = 8_000
MAX_LEGACY_STATE_BYTES = 128 * 1024 * 1024
_CURSOR = re.compile(r"([a-f0-9]{32}):([1-9][0-9]{0,15})\Z")
_TURN: ContextVar[tuple[Path, str] | None] = ContextVar("nexo_transcript_turn", default=None)


@contextmanager
def transcript_turn_scope(store: object, turn_id: str) -> Iterator[None]:
    binding = (store.path, turn_id) if isinstance(store, TranscriptStore) and valid_trace_turn_id(turn_id) else None
    token = _TURN.set(binding)
    try:
        yield
    finally:
        _TURN.reset(token)


class TranscriptStore:
    """One SQLite file per private conversation, with short transactional connections."""

    def __init__(self, path: Path, conversation_id: str) -> None:
        self.path = path.absolute()
        self.conversation_id = conversation_id
        self._lock = _jsonl_lock_for(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        parent_stat = self.path.parent.stat()
        self._parent_identity = (parent_stat.st_dev, parent_stat.st_ino)
        with self._connection(create=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS messages (seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL)"
            )
            db.execute("INSERT OR IGNORE INTO meta VALUES ('conversation_id', ?)", (conversation_id,))
            if self._meta(db, "conversation_id") != conversation_id:
                raise ValueError("El historial pertenece a otra conversacion")
            if not any(row[1] == "turn_id" for row in db.execute("PRAGMA table_info(messages)")):
                db.execute("ALTER TABLE messages ADD COLUMN turn_id TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS message_turn ON messages(turn_id) WHERE turn_id IS NOT NULL")
            db.execute("INSERT OR IGNORE INTO meta VALUES ('generation', ?)", (uuid4().hex,))
            db.execute("INSERT OR IGNORE INTO meta VALUES ('initial_generation', ?)", (self._meta(db, "generation"),))
        self.path.chmod(0o600)

    @contextmanager
    def _connection(self, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            current = self.path.parent.stat()
            if (current.st_dev, current.st_ino) != self._parent_identity or is_link_or_reparse_point(self.path.parent):
                raise ValueError("El directorio de historial cambio")
            if not create and not self.path.is_file():
                raise FileNotFoundError("El historial ya no existe")
            # SQLite can otherwise follow a planted file or journal symlink.
            if any(
                is_link_or_reparse_point(Path(str(self.path) + suffix)) for suffix in ("", "-journal", "-wal", "-shm")
            ):
                raise ValueError("El historial no admite enlaces simbolicos")
            db = sqlite3.connect(self.path, timeout=5)
            try:
                db.execute("PRAGMA secure_delete=ON")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    yield db
            finally:
                db.close()

    @staticmethod
    def _meta(db: sqlite3.Connection, key: str) -> str:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else ""

    @property
    def generation(self) -> str:
        with self._connection() as db:
            return self._meta(db, "generation")

    @property
    def was_reset(self) -> bool:
        with self._connection() as db:
            return self._meta(db, "initial_generation") != self._meta(db, "generation")

    def _message(self, value: object) -> dict[str, Any] | None:
        if (
            not isinstance(value, Mapping)
            or not isinstance(value.get("role"), str)
            or value.get("role") not in {"user", "assistant"}
        ):
            return None
        content = value.get("content")
        if not isinstance(content, str):
            return None
        content = redact_sensitive_text(scrub_secret_arguments(content))
        if len(content) > MAX_HISTORY_CONTENT_CHARS:
            content = content[:MAX_HISTORY_CONTENT_CHARS] + "\n[contenido truncado]"
        message: dict[str, Any] = {"role": value["role"], "content": content}
        raw_refs = value.get("attachment_refs")
        refs: list[dict[str, object]] = []
        if value["role"] == "user" and isinstance(raw_refs, (list, tuple)):
            for raw_ref in raw_refs[:64]:
                try:
                    ref = AttachmentRef.from_dict(raw_ref)
                except ValueError:
                    continue
                if ref.conversation_id == self.conversation_id:
                    payload = ref.to_dict()
                    payload["display_name"] = redact_sensitive_text(ref.display_name)[:255]
                    refs.append(payload)
        if refs:
            message["attachment_refs"] = refs
        if value["role"] == "assistant" and (trace := safe_turn_trace(value.get("turn_trace"))) is not None:
            message["turn_trace"] = trace
        return message

    def append(self, message: Mapping[str, object]) -> None:
        self.append_many((message,))

    def append_many(self, messages: Iterable[object]) -> None:
        binding = _TURN.get()
        turn_id = binding[1] if binding is not None and binding[0] == self.path else None
        with self._connection() as db:
            for raw in messages:
                message = self._message(raw)
                if message is not None:
                    db.execute(
                        "INSERT INTO messages(payload, turn_id) VALUES (?, ?)",
                        (json.dumps(message, ensure_ascii=False), turn_id if message["role"] == "assistant" else None),
                    )
            self._prune(db)

    def record_turn_trace(self, trace: Mapping[str, object]) -> None:
        safe = safe_turn_trace(trace)
        if safe is None:
            return
        with self._connection() as db:
            row = db.execute(
                "SELECT seq, payload FROM messages WHERE turn_id=? ORDER BY seq DESC LIMIT 1", (safe["turn_id"],)
            ).fetchone()
            if row is None:
                return
            seq, payload = row
            message = self._message(json.loads(payload))
            if message is None:
                return
            message["turn_trace"] = safe
            db.execute("UPDATE messages SET payload=? WHERE seq=?", (json.dumps(message, ensure_ascii=False), seq))

    @staticmethod
    def _prune(db: sqlite3.Connection) -> None:
        db.execute(
            "DELETE FROM messages WHERE seq <= COALESCE((SELECT seq FROM messages ORDER BY seq DESC LIMIT 1 OFFSET ?), 0)",
            (MAX_TRANSCRIPT_MESSAGES,),
        )

    def migrate_legacy(self, state_file: Path) -> None:
        """Import only the state snapshot once; an empty/cleared transcript is authoritative."""
        with self._connection() as db:
            if self._meta(db, "migrated"):
                return
            messages: list[object] = []
            if state_file.exists() and not state_file.is_symlink():
                with state_file.open("rb") as handle:
                    raw = handle.read(MAX_LEGACY_STATE_BYTES + 1)
                if len(raw) <= MAX_LEGACY_STATE_BYTES:
                    try:
                        payload = json.loads(raw)
                    except (ValueError, UnicodeError):
                        payload = None
                    if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
                        messages = payload["messages"][-MAX_TRANSCRIPT_MESSAGES:]
            if not db.execute("SELECT 1 FROM messages LIMIT 1").fetchone():
                for value in messages:
                    message = self._message(value)
                    if message is not None:
                        db.execute(
                            "INSERT INTO messages(payload) VALUES (?)", (json.dumps(message, ensure_ascii=False),)
                        )
            db.execute("INSERT OR REPLACE INTO meta VALUES ('migrated', '1')")

    def clear(self) -> None:
        with self._connection() as db:
            db.execute("DELETE FROM messages")
            db.execute("UPDATE meta SET value=? WHERE key='generation'", (uuid4().hex,))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('migrated', '1')")

    def page(self, *, before: str | None = None, limit: int = MAX_HISTORY_PAGE_MESSAGES) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= MAX_HISTORY_PAGE_MESSAGES:
            raise ValueError("El limite de historial debe estar entre 1 y 50")
        match = _CURSOR.fullmatch(before) if isinstance(before, str) else None
        if before is not None and match is None:
            raise ValueError("Cursor de historial invalido")
        with self._connection() as db:
            generation = self._meta(db, "generation")
            if match and match[1] != generation:
                raise ValueError("Cursor de historial obsoleto; vuelve a abrir la conversacion")
            boundary = int(match[2]) if match else 2**63 - 1
            rows = db.execute(
                "SELECT seq,payload FROM messages WHERE seq < ? ORDER BY seq DESC LIMIT ?", (boundary, limit)
            ).fetchall()
            messages: list[dict[str, Any]] = []
            used = 2048  # Envelope/cursor overhead, safely below the NDJSON frame cap.
            for seq, payload in rows:
                message = self._message(json.loads(payload))
                if message is None:
                    continue
                item = {"id": f"{generation}:{seq}", **message}
                size = len(json.dumps(item, ensure_ascii=True).encode("utf-8")) + 2
                if used + size > MAX_HISTORY_PAGE_BYTES and messages:
                    break
                # 8k text + 64 bounded structural refs always fits an otherwise empty page.
                if used + size > MAX_HISTORY_PAGE_BYTES:
                    raise ValueError("Mensaje de historial demasiado grande")
                used += size
                messages.append(item)
            messages.reverse()
            oldest = int(messages[0]["id"].split(":")[1]) if messages else boundary
            more = bool(messages and db.execute("SELECT 1 FROM messages WHERE seq < ? LIMIT 1", (oldest,)).fetchone())
            return {
                "messages": messages,
                "generation": generation,
                "total": int(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]),
                "next_before": f"{generation}:{oldest}" if more else None,
                "reset": before is None,
            }
