from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum
from typing import IO, TYPE_CHECKING, Protocol, TypeAlias

from nexo.ollama_client import ChatClientError

from .health import ProviderHealth

if TYPE_CHECKING:
    from nexo.attachment_turn_context import AttachmentTurnContext


def add_exception_note_safely(error: BaseException, note: str) -> None:
    """Best-effort Python 3.10/hostile-subclass compatible exception notes."""

    try:
        if sys.version_info < (3, 11):
            # Python 3.10 no tiene BaseException.add_note: se replica su efecto sobre
            # ``__notes__`` (lista de str) para que el diagnostico no se pierda.
            notes = getattr(error, "__notes__", None)
            if not isinstance(notes, list):
                notes = []
                # setattr: el stub de 3.10 no declara __notes__ en BaseException.
                setattr(error, "__notes__", notes)  # noqa: B010
            notes.append(str(note))
            return
        add_note = getattr(error, "add_note", None)
        if not callable(add_note):
            return
        add_note(str(note))
    except BaseException:  # noqa: BLE001 - no reemplazar el fallo primario por decoracion
        # Diagnostic decoration must never replace the primary failure.
        return


def block_provider_fallback_safely(error: ProviderError) -> None:
    """Mark non-fallback without invoking a potentially hostile override."""

    try:
        object.__setattr__(error, "_fallback_blocked", True)
    except BaseException:  # noqa: BLE001 - preservar exactamente el fallo primario
        # Preserving the exact primary exception outranks diagnostic routing if
        # a hostile subclass also blocks the base attribute write.
        return


def provider_fallback_is_blocked_safely(error: ProviderError) -> bool:
    """Read the base flag without dispatching a hostile property override."""

    try:
        return bool(object.__getattribute__(error, "_fallback_blocked"))
    except BaseException:
        # Routing fails closed if even the base flag cannot be inspected.
        return True


class ProviderError(ChatClientError):
    """Normalized provider error for every local/cloud backend."""

    _fallback_blocked = False

    @property
    def fallback_blocked(self) -> bool:
        return bool(self._fallback_blocked)

    def block_fallback(self) -> None:
        """Keep this exact error primary while preventing provider switching."""

        self._fallback_blocked = True


class NonFallbackProviderError(ProviderError):
    """Failure that must stay on the selected target instead of rerouting."""

    _fallback_blocked = True


class ModelContentKind(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    PDF = "pdf"


class AttachmentDelivery(str, Enum):
    """How a provider should transport an attachment.

    ``AUTO`` deliberately prefers an inline request. ``FILES`` is the only mode
    that authorizes attempting a provider-side upload, and it is still subject
    to the egress decision port.
    """

    AUTO = "auto"
    INLINE = "inline"
    FILES = "files"


@dataclass(frozen=True)
class TextContent:
    text: str
    kind: ModelContentKind = field(default=ModelContentKind.TEXT, init=False)


@dataclass(frozen=True)
class ToolResultContent:
    """Resultado de una tool devuelto al modelo en la conversacion (rol ``tool``).

    Ola C1 (T-INTEGRACION-ARNES): el contenido es texto ya redactado y
    acotado por el caller; el proveedor solo lo transporta.
    """

    tool_call_id: str
    content: str
    is_error: bool = False
    kind: ModelContentKind = field(default=ModelContentKind.TEXT, init=False)


@dataclass(frozen=True)
class AttachmentContent:
    """Opaque attachment reference safe to move across model boundaries.

    Bytes are obtained through ``AttachmentDeliveryPort`` by attachment and
    conversation ID. The contract intentionally has no path or raw byte field.
    """

    attachment_id: str
    conversation_id: str
    media_type: str
    display_name: str
    kind: ModelContentKind
    delivery: AttachmentDelivery = AttachmentDelivery.AUTO
    purpose: str = "model_input"
    retention: str = "request"

    def __post_init__(self) -> None:
        if self.kind not in {ModelContentKind.IMAGE, ModelContentKind.PDF}:
            raise ValueError("AttachmentContent requiere kind=image o kind=pdf.")
        if not self.attachment_id.strip() or not self.conversation_id.strip():
            raise ValueError("AttachmentContent requiere attachment_id y conversation_id.")
        if not self.media_type.strip():
            raise ValueError("AttachmentContent requiere media_type.")
        name = self.display_name.strip()
        if not name or "/" in name or "\\" in name:
            raise ValueError("display_name debe ser un nombre seguro, no una ruta.")


ModelContent: TypeAlias = TextContent | AttachmentContent | ToolResultContent


@dataclass(frozen=True)
class ToolDefinition:
    """Tool nativa expuesta al modelo via el contrato del proveedor.

    ``parameters`` es JSON Schema (traducido de los hint-maps de ToolSpec por
    ``nexo/tool_schemas.py``); los proveedores lo serializan tal cual al wire.
    """

    name: str
    description: str
    parameters: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolCall:
    """Llamada a tool emitida por el modelo (input NO confiable).

    ``arguments`` llega como texto JSON del wire: el caller DEBE validarlo y
    acotarlo antes de ejecutar nada. Ola C1 solo transporta; C2 consume.
    """

    id: str
    name: str
    arguments: str = ""

    def parsed_arguments(self) -> dict[str, object]:
        import json

        if not self.arguments.strip():
            return {}
        try:
            parsed = json.loads(self.arguments)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}


def snapshot_tool_definitions(tools: Sequence[ToolDefinition]) -> tuple[ToolDefinition, ...]:
    """Detach caller-owned schemas using their exact JSON wire representation."""
    import json

    snapshot: list[ToolDefinition] = []
    for tool in tools:
        if not isinstance(tool, ToolDefinition) or not isinstance(tool.parameters, dict):
            raise TypeError("El manifiesto requiere ToolDefinition con schema JSON.")
        if not isinstance(tool.name, str) or not isinstance(tool.description, str):
            raise TypeError("Nombre y descripcion de tool deben ser texto.")
        parameters = json.loads(json.dumps(tool.parameters, allow_nan=False))
        snapshot.append(ToolDefinition(tool.name, tool.description, parameters))
    return tuple(snapshot)


@dataclass(frozen=True)
class ModelMessage:
    role: str
    content: str | tuple[ModelContent, ...]
    tool_calls: tuple[ToolCall, ...] = ()

    def __post_init__(self) -> None:
        normalized_role = self.role.strip().lower()
        if normalized_role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"Rol de mensaje no soportado: {self.role!r}.")
        object.__setattr__(self, "role", normalized_role)
        calls = tuple(self.tool_calls)
        if calls and normalized_role != "assistant":
            raise ValueError("Las llamadas nativas pertenecen al mensaje assistant.")
        if any(not isinstance(call, ToolCall) for call in calls):
            raise TypeError("ModelMessage.tool_calls requiere ToolCall tipados.")
        object.__setattr__(self, "tool_calls", calls)
        if not isinstance(self.content, (str, tuple)):
            raise TypeError("ModelMessage.content debe ser texto o tuple de bloques tipados.")
        if isinstance(self.content, tuple) and any(
            not isinstance(part, (TextContent, AttachmentContent, ToolResultContent)) for part in self.content
        ):
            raise TypeError("ModelMessage.content contiene un bloque no soportado.")


LegacyModelMessage: TypeAlias = Mapping[str, object]
ModelMessageInput: TypeAlias = ModelMessage | LegacyModelMessage


@dataclass(frozen=True)
class AttachmentDeliveryMetadata:
    """Immutable metadata returned by the blob owner before opening bytes."""

    sha256: str
    size_bytes: int
    media_type: str
    display_name: str

    def __post_init__(self) -> None:
        digest = self.sha256.strip().lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("AttachmentDeliveryMetadata requiere sha256 hexadecimal.")
        if self.size_bytes < 0:
            raise ValueError("AttachmentDeliveryMetadata.size_bytes invalido.")
        if not self.media_type.strip():
            raise ValueError("AttachmentDeliveryMetadata requiere media_type.")
        name = self.display_name.strip()
        if not name or "/" in name or "\\" in name:
            raise ValueError("AttachmentDeliveryMetadata.display_name debe ser un nombre seguro.")


@dataclass(frozen=True)
class AttachmentBinding:
    """One immutable attachment manifest shared by approval and provider wire.

    ``content`` identifies the opaque Front 3 object. ``metadata`` is the
    authoritative snapshot approved for this attempt; providers must compare it
    with a fresh ``describe`` and with the bytes opened for delivery.
    """

    content: AttachmentContent
    metadata: AttachmentDeliveryMetadata

    @property
    def key(self) -> tuple[str, ...]:
        return attachment_content_key(self.content)


@dataclass(frozen=True)
class AttachmentDeliveryStream(AttachmentDeliveryMetadata):
    """Authoritative metadata plus a stream for one immutable blob lease."""

    stream: IO[bytes]


class AttachmentDeliveryPort(Protocol):
    """Provider-facing adapter supplied over the Front 3 attachment authority.

    The implementation must enforce both ID ownership and stream lifetime.
    Providers never receive or reconstruct an original local path.
    """

    def describe(
        self,
        *,
        attachment_id: str,
        conversation_id: str,
    ) -> AttachmentDeliveryMetadata: ...

    def open_stream(
        self,
        *,
        attachment_id: str,
        conversation_id: str,
        expected: AttachmentDeliveryMetadata,
    ) -> AbstractContextManager[AttachmentDeliveryStream]: ...


@dataclass(frozen=True)
class ProviderModelInfo:
    model: str
    display_name: str = ""
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelRequest:
    alias: str
    model: str
    messages: Sequence[ModelMessageInput]
    max_output_tokens: int = 0
    json_mode: bool = False
    stream_callback: Callable[[str], None] | None = None
    extra_headers: dict[str, str] | None = None
    extra_payload: dict[str, object] | None = None
    advanced: dict[str, object] = field(default_factory=dict)
    attachment_context: AttachmentTurnContext | None = None
    operation_id: str = ""
    reasoning_effort: str = ""
    permission_mode: str = "ask"
    attachment_bindings: tuple[AttachmentBinding, ...] = ()
    # Ola C1: tools nativas del proveedor. Vacio = sin protocolo de tools
    # (camino actual). Los args que el modelo devuelva son input NO confiable.
    tools: tuple[ToolDefinition, ...] = ()
    tool_choice: str = "auto"
    # Ola D: el perfil opto por prompt caching (`supports_prompt_caching`). Los providers con
    # cache explicita (Anthropic `cache_control`) marcan sus puntos de corte; el resto lo ignora.
    prompt_caching: bool = False

    def __post_init__(self) -> None:
        # Provider implementations must never observe caller-owned mutable
        # message containers after policy/approval decisions have been made.
        object.__setattr__(self, "messages", normalize_model_messages(self.messages))
        object.__setattr__(self, "attachment_bindings", tuple(self.attachment_bindings))
        object.__setattr__(self, "tools", snapshot_tool_definitions(self.tools))


@dataclass(frozen=True)
class ModelResponse:
    provider: str
    alias: str
    model: str
    content: str
    latency_ms: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    raw: dict[str, object] | None = None
    # Ola C1: llamadas a tools que el modelo quiere ejecutar (input NO
    # confiable; C2 las valida y ejecuta via fences vigentes). finish_reason
    # del wire ("stop", "tool_calls", "length"...; "" si no viene).
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""
    first_token_ms: int | None = None

    @property
    def ttft_status(self) -> str:
        return "measured" if self.first_token_ms is not None else "unknown"

    @property
    def tokens_per_second(self) -> float:
        if self.latency_ms <= 0 or self.output_tokens <= 0:
            return 0.0
        return round(self.output_tokens / max(0.001, self.latency_ms / 1000.0), 3)


class ModelProvider:
    name: str = "provider"

    def is_available(self) -> bool:
        return self.healthcheck().available

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        """Estado del backend. ``force=True`` exige medir la red de verdad,
        atravesando cualquier cache intermedia (p. ej. list_models de Ollama)."""
        raise NotImplementedError

    def generate(self, request: ModelRequest) -> ModelResponse:
        raise NotImplementedError

    def supports_streaming(self) -> bool:
        return False

    def supports_json_mode(self) -> bool:
        return False

    def supports_tools(self) -> bool:
        """Si el provider habla tools nativos del proveedor (Ola C1).

        Default False: los providers que no lo implementan siguen con el
        protocolo JSON de siempre; nada cambia para ellos.
        """
        return False

    def supports_attachment_context(self) -> bool:
        """Whether ``generate`` consumes ModelRequest.attachment_context natively."""
        return False

    def capabilities(self) -> tuple[str, ...]:
        return ("chat",)

    def list_models(self) -> tuple[ProviderModelInfo, ...]:
        raise ProviderError(f"{self.name} no expone inventario de modelos.")

    @staticmethod
    def _approx_message_tokens(messages: Sequence[ModelMessageInput]) -> int:
        total_chars = 0
        for message in normalize_model_messages(messages):
            if isinstance(message.content, str):
                total_chars += len(message.content)
                continue
            total_chars += sum(len(part.text) for part in message.content if isinstance(part, TextContent))
        return max(1, total_chars // 4)

    @staticmethod
    def _approx_output_tokens(content: str) -> int:
        return max(1, len(content) // 4) if content else 0

    @staticmethod
    def _elapsed_ms(start: float) -> int:
        return max(0, int(round((time.perf_counter() - start) * 1000)))

    @staticmethod
    def _track_ttft(
        start: float,
        upstream: Callable[[str], None] | None,
    ) -> tuple[Callable[[str], None] | None, Callable[[], int | None]]:
        if upstream is None:
            return None, lambda: None
        first_token_ms: list[int | None] = [None]

        def wrapped(chunk: str) -> None:
            if chunk and first_token_ms[0] is None:
                first_token_ms[0] = max(0, int(round((time.perf_counter() - start) * 1000)))
            upstream(chunk)

        return wrapped, lambda: first_token_ms[0]


def normalize_model_messages(messages: Sequence[ModelMessageInput]) -> tuple[ModelMessage, ...]:
    """Create a deeply immutable snapshot at the model boundary."""

    normalized: list[ModelMessage] = []
    for message in tuple(messages):
        if isinstance(message, ModelMessage):
            if isinstance(message.content, str):
                content: str | tuple[ModelContent, ...] = str(message.content)
            else:
                content = tuple(_snapshot_model_content(part) for part in message.content)
            normalized.append(ModelMessage(role=str(message.role), content=content, tool_calls=message.tool_calls))
            continue
        if not isinstance(message, Mapping):
            raise TypeError("Cada mensaje debe implementar ModelMessage o el contrato legacy.")
        role = str(message.get("role", "")).strip().lower()
        legacy_content = message.get("content", "")
        if not isinstance(legacy_content, str):
            raise TypeError("El contrato legacy solo admite content de texto.")
        normalized.append(ModelMessage(role=role, content=legacy_content))
    return tuple(normalized)


def attachment_content_key(content: AttachmentContent) -> tuple[str, ...]:
    """Canonical identity for deduplication and approval binding."""

    return (
        content.conversation_id,
        content.attachment_id,
        content.kind.value,
        content.delivery.value,
        content.purpose,
        content.retention,
    )


def _snapshot_model_content(content: ModelContent) -> ModelContent:
    if isinstance(content, TextContent):
        return TextContent(text=str(content.text))
    if isinstance(content, ToolResultContent):
        return ToolResultContent(
            tool_call_id=str(content.tool_call_id),
            content=str(content.content),
            is_error=bool(content.is_error),
        )
    if not isinstance(content, AttachmentContent):
        raise TypeError("Bloque de contenido de modelo no soportado.")
    return AttachmentContent(
        attachment_id=str(content.attachment_id),
        conversation_id=str(content.conversation_id),
        media_type=str(content.media_type),
        display_name=str(content.display_name),
        kind=content.kind,
        delivery=content.delivery,
        purpose=str(content.purpose),
        retention=str(content.retention),
    )


def legacy_text_messages(messages: Sequence[ModelMessageInput]) -> list[dict[str, str]]:
    """Render text-only providers while rejecting unsupported native content.

    Los resultados de tools (rol ``tool``) se renderizan como texto plano: un
    provider sin tools nativos puede seguir conversando tras ejecutarlas por
    protocolo JSON; el framing lo aporta el caller, no el provider.
    """

    rendered: list[dict[str, str]] = []
    for message in normalize_model_messages(messages):
        if isinstance(message.content, str):
            content = message.content
        else:
            if any(isinstance(part, AttachmentContent) for part in message.content):
                raise ProviderError("El provider seleccionado no admite adjuntos nativos.")
            pieces: list[str] = []
            for part in message.content:
                if isinstance(part, TextContent):
                    pieces.append(part.text)
                elif isinstance(part, ToolResultContent):
                    prefix = "[ERROR]" if part.is_error else f"[tool {part.tool_call_id}]"
                    pieces.append(f"{prefix} {part.content}")
            content = "\n".join(pieces)
        rendered.append({"role": message.role.strip().lower(), "content": content})
    return rendered
