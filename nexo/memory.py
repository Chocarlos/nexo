from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from nexo.prompt_cache import CONTEXT_MARKER, SUMMARY_MARKER
from nexo.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from nexo.conversation_attachments import AttachmentRef

Message = dict[str, object]
PromptMessage = dict[str, str]
ALLOWED_MEMORY_ROLES = {"user", "assistant"}
MAX_PERSISTED_MESSAGE_CHARS = 8000

# Anclas deterministas del fallback sin LLM (#0229): rutas de archivos,
# simbolos entre backticks y lineas de error/excepcion. Aunque el extracto
# se recorte, el auto-trim jamas olvida que archivos se tocaron.
_PATH_ANCHOR_RE = re.compile(
    r"(?:[A-Za-z]:)?[\w./\\-]+\.(?:py|tsx|ts|json|js|md|yaml|yml|toml)(?![\w.])", re.IGNORECASE
)
_BACKTICK_ANCHOR_RE = re.compile(r"`[^`\n]{1,80}`")
_ERROR_ANCHOR_RE = re.compile(r"\b\w*(?:Error|Exception):[^\r\n]{0,160}")
_ANCHOR_MAX_ITEMS = 12
_ANCHOR_MAX_CHARS = 300


def _deterministic_anchors(content_raw: str) -> str:
    """Extrae rutas, simbolos ```...``` y lineas Error/Exception de un mensaje.

    Devuelve una sola linea redactada (los backticks podrian envolver un
    secreto); vacio si no hay anclas.
    """
    safe = redact_sensitive_text(content_raw)
    matches = sorted(
        (match for regex in (_PATH_ANCHOR_RE, _BACKTICK_ANCHOR_RE, _ERROR_ANCHOR_RE) for match in regex.finditer(safe)),
        key=lambda match: match.start(),
    )
    found: list[str] = []
    for match in matches:
        candidate = " ".join(match.group().split())
        if candidate in found:
            continue
        remaining = _ANCHOR_MAX_CHARS - len(" ; ".join(found)) - (3 if found else 0)
        if remaining <= 3 or len(found) >= _ANCHOR_MAX_ITEMS:
            break
        found.append(candidate if len(candidate) <= remaining else candidate[: remaining - 3] + "...")
    return " ; ".join(found)


@dataclass
class ConversationMemory:
    max_messages: int
    summary_max_chars: int
    _messages: list[Message] = field(default_factory=list)
    _summary: str = ""
    on_add: Callable[[Message], None] | None = field(default=None, repr=False, compare=False)
    on_clear: Callable[[], None] | None = field(default=None, repr=False, compare=False)

    def add(
        self,
        role: str,
        content: str,
        *,
        attachment_refs: Sequence[AttachmentRef] = (),
    ) -> None:
        message: Message = {"role": role, "content": content}
        if attachment_refs:
            if role != "user":
                raise ValueError("Solo los mensajes de usuario pueden llevar attachment_refs")
            message["attachment_refs"] = [ref.to_dict() for ref in attachment_refs]
        if self.on_add is not None:
            self.on_add(message)
        self._messages.append(message)
        self._trim()

    def build_messages(
        self,
        system_prompt: str,
        *,
        active_context: str = "",
        summary_budget_chars: int | None = None,
        active_context_budget_chars: int | None = None,
        turn_guidance: str = "",
        layout: str = "head",
    ) -> list[PromptMessage]:
        """Arma los mensajes del turno (sin el mensaje user final, que agrega el caller).

        `head` (legacy): [system][resumen][contexto][historial].
        `tail`: [system estatico][historial][resumen][contexto][guia del turno]. Lo que cambia por
        turno va DESPUES del historial, asi el prefijo [system estatico + historial] solo crece y
        puede reusarse (KV-cache local, prompt caching cloud); su hash (`PromptPrefixTracker`) no
        cambia entre turnos.
        """
        messages: list[PromptMessage] = [{"role": "system", "content": system_prompt}]
        history: list[PromptMessage] = [
            {"role": str(item.get("role", "")), "content": str(item.get("content", ""))} for item in self._messages
        ]
        dynamic: list[PromptMessage] = []
        if self._summary:
            summary_text = self._clip_budgeted_text(
                self._summary,
                summary_budget_chars,
                preserve_tail=True,
            )
            dynamic.append({"role": "system", "content": f"{SUMMARY_MARKER}\n{summary_text}"})
        if active_context:
            active_text = self._clip_budgeted_text(
                active_context,
                active_context_budget_chars,
                preserve_tail=False,
            )
            dynamic.append({"role": "system", "content": f"{CONTEXT_MARKER}\n{active_text}"})
        if layout == "tail":
            if turn_guidance:
                dynamic.append({"role": "system", "content": turn_guidance})
            return [*messages, *history, *dynamic]
        return [*messages, *dynamic, *history]

    def clear(self) -> None:
        if self.on_clear is not None:
            self.on_clear()
        self._messages.clear()
        self._summary = ""

    def compact(self, summary: str, *, keep_recent: int = 0) -> int:
        """Reemplaza el resumen rodante por `summary` y vacia el historial que ve el modelo.

        A diferencia de `clear()` NO dispara `on_clear`: el transcript visible del usuario no se borra.
        Con ``keep_recent`` (>0) los ultimos N mensajes quedan LITERALES en el historial (cola viva:
        el turno siguiente conserva la ultima pregunta/respuesta exacta y el prefijo de cache); el
        resumen debe cubrirlos tambien si importa su contenido. Devuelve cuantos mensajes quedaron
        fuera del contexto del modelo.
        """
        keep = max(0, int(keep_recent))
        dropped = max(0, len(self._messages) - keep)
        if keep:
            self._messages = self._messages[-keep:]
        else:
            self._messages.clear()
        self._summary = str(summary or "")[: self.summary_max_chars]
        return dropped

    def load(self, *, messages: list[dict[str, object]] | list[dict[str, str]], summary: str) -> None:
        cleaned: list[Message] = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "")).strip()
            if role not in ALLOWED_MEMORY_ROLES:
                continue
            content = str(item.get("content", ""))
            message: Message = {"role": role, "content": content[:MAX_PERSISTED_MESSAGE_CHARS]}
            refs = _safe_attachment_ref_dicts(item.get("attachment_refs")) if role == "user" else []
            if refs:
                message["attachment_refs"] = refs
            cleaned.append(message)
        self._messages = cleaned[-self.max_messages :]
        self._summary = str(summary or "")[: self.summary_max_chars]

    def snapshot(self) -> tuple[list[Message], str]:
        copied: list[Message] = []
        for item in self._messages:
            message = dict(item)
            raw_refs = message.get("attachment_refs")
            if isinstance(raw_refs, list):
                message["attachment_refs"] = [dict(ref) for ref in raw_refs if isinstance(ref, dict)]
            copied.append(message)
        return copied, self._summary

    def apply_attachment_ref_overlay(self, overlay: tuple[tuple[AttachmentRef, ...], ...]) -> None:
        if not overlay:
            return
        offset = max(0, len(overlay) - len(self._messages))
        relevant = overlay[offset:]
        if len(relevant) < len(self._messages):
            relevant = ((),) * (len(self._messages) - len(relevant)) + relevant
        for message, refs in zip(self._messages, relevant, strict=False):
            if message.get("role") != "user" or not refs:
                continue
            message["attachment_refs"] = [ref.to_dict() for ref in refs]

    def restore_attachment_refs_from_journal(
        self,
        rows: list[dict[str, object]],
        *,
        conversation_id: str | None,
    ) -> None:
        """Best-effort fallback when an older state snapshot lacks rich refs."""
        from nexo.attachment_history import refs_from_journal_row

        used_indices: set[int] = set()
        for row in reversed(rows):
            refs = refs_from_journal_row(row, conversation_id=conversation_id)
            if not refs:
                continue
            user = str(row.get("user", ""))
            for index in range(len(self._messages) - 1, -1, -1):
                if index in used_indices:
                    continue
                message = self._messages[index]
                if message.get("role") != "user" or str(message.get("content", "")) != user:
                    continue
                if not message.get("attachment_refs"):
                    message["attachment_refs"] = [ref.to_dict() for ref in refs]
                used_indices.add(index)
                break

    def _trim(self) -> None:
        if len(self._messages) <= self.max_messages:
            return
        overflow = len(self._messages) - self.max_messages
        chunk_size = max(2, overflow + 2)
        chunk_size = min(chunk_size, len(self._messages))
        if chunk_size % 2 != 0 and chunk_size < len(self._messages):
            chunk_size += 1
        archived = self._messages[:chunk_size]
        del self._messages[:chunk_size]
        summary_update = self._summarize_chunk(archived)
        self._summary = self._merge_summary(self._summary, summary_update)

    def _summarize_chunk(self, messages: list[Message]) -> str:
        bullet_lines: list[str] = []
        for message in messages:
            role = "Usuario" if message.get("role") == "user" else "Asistente"
            raw = redact_sensitive_text(str(message.get("content", "")))
            content = " ".join(raw.split())
            anchors = _deterministic_anchors(raw)
            if len(content) > 220:
                content = f"{content[:220]}..."
            if anchors:
                content = f"[Rutas/simbolos: {anchors}] {content}"
            bullet_lines.append(f"- {role}: {content}")
        return "\n".join(bullet_lines)

    def _merge_summary(self, current_summary: str, new_summary: str) -> str:
        merged = "\n".join(part for part in [current_summary, new_summary] if part)
        if len(merged) <= self.summary_max_chars:
            return merged
        return f"...\n{merged[-self.summary_max_chars :]}"

    @staticmethod
    def _clip_budgeted_text(text: str, max_chars: int | None, *, preserve_tail: bool) -> str:
        if max_chars is None or max_chars <= 0 or len(text) <= max_chars:
            return text
        if preserve_tail:
            return f"...\n{text[-max_chars:]}"
        head = max(250, int(max_chars * 0.6))
        tail = max(120, max_chars - head - 40)
        return f"{text[:head]}\n...\n{text[-tail:]}"


def _safe_attachment_ref_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    from nexo.conversation_attachments import AttachmentRef

    refs: list[dict[str, object]] = []
    for item in value:
        try:
            refs.append(AttachmentRef.from_dict(item).to_dict())
        except ValueError:
            continue
    return refs
