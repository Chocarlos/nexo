"""Persistencia privada y autenticada del intento exacto de cloud fallback.

Los jobs solo conservan el manifiesto allowlisted que puede llegar al bridge.
El prompt y las referencias tipadas de adjuntos viven en este store privado,
ligados por HMAC a un job/attempt concreto.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path

from nexo.llm_providers.base import (
    AttachmentContent,
    AttachmentDelivery,
    ModelContentKind,
    ModelMessage,
    TextContent,
    ToolCall,
    ToolDefinition,
    ToolResultContent,
    normalize_model_messages,
    snapshot_tool_definitions,
)
from nexo.native_tool_state import NativeToolCheckpoint
from nexo.storage import atomic_write_json

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class CloudRetrySnapshot:
    attempt_id: str
    conversation_id: str
    selected_cloud_profile: str
    profile_fingerprint: str
    reason: str
    reasoning_effort: str
    messages: tuple[ModelMessage, ...]
    tools: tuple[ToolDefinition, ...] = ()
    native_loop: NativeToolCheckpoint | None = None

    def __post_init__(self) -> None:
        for value, field in (
            (self.attempt_id, "attempt_id"),
            (self.conversation_id, "conversation_id"),
            (self.selected_cloud_profile, "selected_cloud_profile"),
        ):
            if not isinstance(value, str) or not _ID_RE.fullmatch(value):
                raise ValueError(f"CloudRetrySnapshot.{field} invalido")
        if not re.fullmatch(r"[0-9a-f]{64}", self.profile_fingerprint):
            raise ValueError("CloudRetrySnapshot.profile_fingerprint invalido")
        if not isinstance(self.reason, str) or not isinstance(self.reasoning_effort, str):
            raise ValueError("CloudRetrySnapshot metadata invalida")
        object.__setattr__(self, "messages", normalize_model_messages(self.messages))
        object.__setattr__(self, "tools", snapshot_tool_definitions(self.tools))

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": 1,
            "attempt_id": self.attempt_id,
            "conversation_id": self.conversation_id,
            "selected_cloud_profile": self.selected_cloud_profile,
            "profile_fingerprint": self.profile_fingerprint,
            "reason": self.reason,
            "reasoning_effort": self.reasoning_effort,
            "messages": [_message_to_dict(message) for message in self.messages],
        }
        if self.tools:
            payload["tools"] = [
                {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
                for tool in self.tools
            ]
        if self.native_loop is not None:
            payload["native_loop"] = self.native_loop.to_dict()
        return payload

    @classmethod
    def from_dict(cls, payload: object) -> CloudRetrySnapshot:
        fields = {
            "schema_version",
            "attempt_id",
            "conversation_id",
            "selected_cloud_profile",
            "profile_fingerprint",
            "reason",
            "reasoning_effort",
            "messages",
        }
        if (
            not isinstance(payload, dict)
            or not fields <= set(payload) <= fields | {"tools", "native_loop"}
            or payload.get("schema_version") != 1
        ):
            raise ValueError("Snapshot cloud privado invalido")
        raw_messages = payload.get("messages")
        if not isinstance(raw_messages, list) or not raw_messages or len(raw_messages) > 512:
            raise ValueError("Snapshot cloud contiene mensajes invalidos")
        return cls(
            attempt_id=_required_string(payload, "attempt_id"),
            conversation_id=_required_string(payload, "conversation_id"),
            selected_cloud_profile=_required_string(payload, "selected_cloud_profile"),
            profile_fingerprint=_required_string(payload, "profile_fingerprint"),
            reason=payload["reason"] if isinstance(payload["reason"], str) else _raise("reason invalido"),
            reasoning_effort=(
                payload["reasoning_effort"]
                if isinstance(payload["reasoning_effort"], str)
                else _raise("reasoning_effort invalido")
            ),
            messages=tuple(_message_from_dict(item) for item in raw_messages),
            tools=_tools_from_dict(payload.get("tools", [])),
            native_loop=NativeToolCheckpoint.from_dict(payload["native_loop"]) if "native_loop" in payload else None,
        )


class CloudRetryStore:
    """Store local privado. El fingerprint es un MAC, no un hash reescribible."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._secret_path = self.root / ".snapshot-key"
        self._lock = threading.RLock()

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> CloudRetryStore:
        return cls(Path(data_dir) / "private" / "cloud-retries")

    def save(self, job_id: str, snapshot: CloudRetrySnapshot) -> str:
        path = self._path(job_id)
        payload = snapshot.to_dict()
        canonical = _canonical(payload)
        if len(canonical) > _MAX_SNAPSHOT_BYTES:
            raise ValueError("Snapshot cloud excede el limite privado")
        mac = hmac.new(self._secret(), canonical, hashlib.sha256).hexdigest()
        envelope = {"schema_version": 1, "payload": payload, "mac": mac}
        with self._lock:
            atomic_write_json(path, envelope)
            _make_private(path)
        return mac

    def load(self, job_id: str, *, expected_fingerprint: str) -> CloudRetrySnapshot:
        if not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint):
            raise ValueError("Fingerprint cloud invalido")
        path = self._path(job_id)
        with self._lock:
            try:
                if path.stat().st_size > _MAX_SNAPSHOT_BYTES:
                    raise ValueError("Snapshot cloud privado excede el limite")
                envelope = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError("Snapshot cloud privado ausente o corrupto") from exc
        if not isinstance(envelope, dict) or set(envelope) != {"schema_version", "payload", "mac"}:
            raise ValueError("Envelope cloud privado invalido")
        if envelope.get("schema_version") != 1 or not isinstance(envelope.get("payload"), dict):
            raise ValueError("Version de snapshot cloud no soportada")
        actual = envelope.get("mac")
        computed = hmac.new(self._secret(), _canonical(envelope["payload"]), hashlib.sha256).hexdigest()
        if not isinstance(actual, str) or not hmac.compare_digest(actual, computed):
            raise ValueError("Snapshot cloud privado fue alterado")
        if not hmac.compare_digest(actual, expected_fingerprint):
            raise ValueError("Snapshot cloud no coincide con el job")
        return CloudRetrySnapshot.from_dict(envelope["payload"])

    def delete(self, job_id: str) -> None:
        path = self._path(job_id)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                return

    def _path(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", job_id):
            raise ValueError("job_id cloud invalido")
        return self.root / f"{job_id}.json"

    def _secret(self) -> bytes:
        with self._lock:
            try:
                raw = self._secret_path.read_bytes()
            except FileNotFoundError:
                raw = secrets.token_bytes(32)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                try:
                    descriptor = os.open(self._secret_path, flags, 0o600)
                except FileExistsError:
                    raw = self._secret_path.read_bytes()
                else:
                    with os.fdopen(descriptor, "wb") as stream:
                        stream.write(raw)
                    _make_private(self._secret_path)
            if len(raw) != 32:
                raise ValueError("Clave de snapshots cloud invalida")
            return raw


def _message_to_dict(message: ModelMessage) -> dict[str, object]:
    if isinstance(message.content, str):
        content: object = {"kind": "text_message", "text": message.content}
    else:
        blocks: list[dict[str, object]] = []
        for block in message.content:
            if isinstance(block, TextContent):
                blocks.append({"kind": "text", "text": block.text})
            elif isinstance(block, ToolResultContent):
                blocks.append(
                    {
                        "kind": "tool_result",
                        "tool_call_id": block.tool_call_id,
                        "content": block.content,
                        "is_error": block.is_error,
                    }
                )
            elif isinstance(block, AttachmentContent):
                blocks.append(
                    {
                        "kind": block.kind.value,
                        "attachment_id": block.attachment_id,
                        "conversation_id": block.conversation_id,
                        "media_type": block.media_type,
                        "display_name": block.display_name,
                        "delivery": block.delivery.value,
                        "purpose": block.purpose,
                        "retention": block.retention,
                    }
                )
            else:  # pragma: no cover - normalize_model_messages ya lo impide
                raise TypeError("Bloque cloud no soportado")
        content = {"kind": "blocks", "items": blocks}
    payload: dict[str, object] = {"role": message.role, "content": content}
    if message.tool_calls:
        payload["tool_calls"] = [
            {"id": call.id, "name": call.name, "arguments": call.arguments} for call in message.tool_calls
        ]
    return payload


def _message_from_dict(payload: object) -> ModelMessage:
    if not isinstance(payload, dict) or set(payload) not in ({"role", "content"}, {"role", "content", "tool_calls"}):
        raise ValueError("Mensaje cloud privado invalido")
    calls = _calls_from_dict(payload.get("tool_calls", []))
    role = _required_string(payload, "role")
    content = payload.get("content")
    if not isinstance(content, dict):
        raise ValueError("Contenido cloud privado invalido")
    if set(content) == {"kind", "text"} and content.get("kind") == "text_message":
        text = content.get("text")
        if not isinstance(text, str):
            raise ValueError("Texto cloud privado invalido")
        return ModelMessage(role=role, content=text, tool_calls=calls)
    if set(content) != {"kind", "items"} or content.get("kind") != "blocks":
        raise ValueError("Bloques cloud privados invalidos")
    items = content.get("items")
    if not isinstance(items, list) or len(items) > 256:
        raise ValueError("Cantidad de bloques cloud invalida")
    blocks: list[TextContent | AttachmentContent | ToolResultContent] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Bloque cloud privado invalido")
        if set(item) == {"kind", "text"} and item.get("kind") == "text":
            text = item.get("text")
            if not isinstance(text, str):
                raise ValueError("Texto de bloque cloud invalido")
            blocks.append(TextContent(text))
            continue
        if set(item) == {"kind", "tool_call_id", "content", "is_error"} and item.get("kind") == "tool_result":
            if not isinstance(item["content"], str) or not isinstance(item["is_error"], bool):
                raise ValueError("Resultado de tool cloud invalido")
            blocks.append(ToolResultContent(_required_string(item, "tool_call_id"), item["content"], item["is_error"]))
            continue
        expected = {
            "kind",
            "attachment_id",
            "conversation_id",
            "media_type",
            "display_name",
            "delivery",
            "purpose",
            "retention",
        }
        if set(item) != expected or item.get("kind") not in {"image", "pdf"}:
            raise ValueError("Adjunto cloud privado invalido")
        blocks.append(
            AttachmentContent(
                attachment_id=_required_string(item, "attachment_id"),
                conversation_id=_required_string(item, "conversation_id"),
                media_type=_required_string(item, "media_type"),
                display_name=_required_string(item, "display_name"),
                kind=ModelContentKind(_required_string(item, "kind")),
                delivery=AttachmentDelivery(_required_string(item, "delivery")),
                purpose=_required_string(item, "purpose"),
                retention=_required_string(item, "retention"),
            )
        )
    return ModelMessage(role=role, content=tuple(blocks), tool_calls=calls)


def _calls_from_dict(payload: object) -> tuple[ToolCall, ...]:
    if not isinstance(payload, list) or len(payload) > 16:
        raise ValueError("Llamadas de tool cloud invalidas")
    calls: list[ToolCall] = []
    for item in payload:
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "name", "arguments"}
            or not isinstance(item["arguments"], str)
        ):
            raise ValueError("Llamada de tool cloud invalida")
        calls.append(ToolCall(_required_string(item, "id"), _required_string(item, "name"), item["arguments"]))
    return tuple(calls)


def _tools_from_dict(payload: object) -> tuple[ToolDefinition, ...]:
    if not isinstance(payload, list) or len(payload) > 1024:
        raise ValueError("Manifiesto de tools cloud invalido")
    tools: list[ToolDefinition] = []
    for item in payload:
        if not isinstance(item, dict) or set(item) != {"name", "description", "parameters"}:
            raise ValueError("Definicion de tool cloud invalida")
        if not isinstance(item["description"], str) or not isinstance(item["parameters"], dict):
            raise ValueError("Schema de tool cloud invalido")
        tools.append(ToolDefinition(_required_string(item, "name"), item["description"], item["parameters"]))
    return tuple(tools)


def _required_string(payload: dict[str, object], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} invalido")
    return value


def _raise(message: str):
    raise ValueError(message)


def _canonical(payload: object) -> bytes:
    try:
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("Snapshot cloud no es serializable") from exc


def _make_private(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError:
        pass
