from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import IO
from urllib.parse import urlparse

import requests

from nexo.cancellation import OperationCancelled, raise_if_cancelled
from nexo.conversation_scope import PermissionMode
from nexo.credentials import resolve_api_key
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
from nexo.provider_egress import (
    EgressActivity,
    EgressApprovalRequired,
    EgressDecisionPort,
    EgressDisposition,
    EgressRequest,
)

from .anthropic_cache import (
    fold_late_context,
    mark_history_breakpoint,
    system_payload,
    trailing_context_message,
)
from .base import (
    AttachmentBinding,
    AttachmentContent,
    AttachmentDelivery,
    AttachmentDeliveryMetadata,
    AttachmentDeliveryPort,
    AttachmentDeliveryStream,
    ModelContentKind,
    ModelMessage,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    NonFallbackProviderError,
    ProviderError,
    ProviderModelInfo,
    TextContent,
    ToolCall,
    ToolDefinition,
    ToolResultContent,
    add_exception_note_safely,
    attachment_content_key,
    block_provider_fallback_safely,
    normalize_model_messages,
)
from .health import ProviderHealth

ANTHROPIC_API_VERSION = "2023-06-01"
ANTHROPIC_FILES_BETA = "files-api-2025-04-14"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_API_KEY_ENV = "ANTHROPIC_API_KEY"
_IMAGE_MEDIA_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
_FILES_UNAVAILABLE_STATUSES = {404, 405, 501}
_DELETE_RETRY_STATUSES = {429, 500, 502, 503, 504, 529}
_SAFE_ERROR_TYPES = {
    "api_error",
    "authentication_error",
    "billing_error",
    "invalid_request_error",
    "not_found_error",
    "overloaded_error",
    "permission_error",
    "rate_limit_error",
    "request_too_large",
    "timeout_error",
}


@dataclass(frozen=True)
class _RemoteUpload:
    file_id: str
    request: EgressRequest


class _CleanupFailureKind(str, Enum):
    DELETE_NOT_CONFIRMED = "delete_not_confirmed"
    DELETE_EXCEPTION = "delete_exception"
    DELETE_KEYBOARD_INTERRUPT = "delete_keyboard_interrupt"
    DELETE_GENERATOR_EXIT = "delete_generator_exit"
    DELETE_SYSTEM_EXIT = "delete_system_exit"
    DELETE_BASE_EXCEPTION = "delete_base_exception"
    AUDIT_EXCEPTION = "audit_exception"
    AUDIT_INTERRUPTED = "audit_interrupted"


class _CleanupAuditError(BaseException):
    def __init__(self, original: BaseException, *, activity_event: str) -> None:
        self.original = original
        self.activity_event = activity_event
        super().__init__("cleanup audit sink failed")


@dataclass(frozen=True)
class _CleanupFailure:
    kind: _CleanupFailureKind
    exception: BaseException | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class _CleanupOutcome:
    failures: tuple[_CleanupFailure, ...] = ()

    @property
    def first_control_exception(self) -> BaseException | None:
        return next(
            (
                failure.exception
                for failure in self.failures
                if failure.exception is not None and not isinstance(failure.exception, Exception)
            ),
            None,
        )

    def safe_summary(self) -> str:
        kinds = tuple(dict.fromkeys(failure.kind.value for failure in self.failures))
        return ", ".join(kinds) or "delete_not_confirmed"


@dataclass(frozen=True)
class _AttachmentPreflight:
    request: EgressRequest
    metadata: AttachmentDeliveryMetadata


class AnthropicProvider(ModelProvider):
    name = "anthropic"

    def __init__(
        self,
        *,
        alias: str,
        model: str,
        base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
        api_key_env: str = DEFAULT_ANTHROPIC_API_KEY_ENV,
        timeout_seconds: int = 120,
        attachment_port: AttachmentDeliveryPort | None = None,
        egress_port: EgressDecisionPort | None = None,
        declared_capabilities: tuple[str, ...] = ("chat", "streaming", "image", "pdf"),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.alias = alias
        self.model = model
        self.base_url = _validated_base_url(base_url)
        self.api_key_env = api_key_env or DEFAULT_ANTHROPIC_API_KEY_ENV
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.attachment_port = attachment_port
        self.egress_port = egress_port
        self._declared_capabilities = tuple(dict.fromkeys(declared_capabilities))
        self._model_capabilities: dict[str, tuple[str, ...]] = {}
        self._sleep = sleep

    def capabilities(self) -> tuple[str, ...]:
        # Ola C1: las tools nativas del Messages API aplican a todo target
        # Anthropic, por lo que el tag "tools" acompania siempre a las
        # capacidades declaradas estaticamente.
        return tuple(dict.fromkeys((*self._declared_capabilities, "tools")))

    def supports_streaming(self) -> bool:
        return True

    def supports_tools(self) -> bool:
        """Anthropic habla tools nativas del Messages API (Ola C1)."""

        return True

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        del force
        started = time.perf_counter()
        try:
            models = self.list_models()
            available = any(item.model == self.model for item in models)
            error = None if available else f"modelo '{self.model}' no anunciado por Anthropic"
        except ProviderError as exc:
            available = False
            error = str(exc)
        return ProviderHealth(
            provider=self.name,
            alias=self.alias,
            available=available,
            endpoint=self.base_url,
            model=self.model,
            latency_ms=self._elapsed_ms(started),
            error=error,
            capabilities=self.capabilities(),
        )

    def list_models(self, *, egress_grant: EgressGrant | None = None) -> tuple[ProviderModelInfo, ...]:
        raise_if_cancelled()
        self._enforce_egress(purpose="anthropic_list_models", grant=egress_grant)
        headers = self._headers()
        models: list[ProviderModelInfo] = []
        after_id = ""
        for _page in range(20):
            params: dict[str, str | int] = {"limit": 1000}
            if after_id:
                params["after_id"] = after_id
            response = self._get("/v1/models", headers=headers, params=params)
            try:
                payload = self._json_or_error(response, operation="listar modelos")
            finally:
                response.close()
            raw_models = payload.get("data")
            if not isinstance(raw_models, list):
                raise ProviderError("Anthropic devolvio un inventario de modelos invalido.")
            for raw in raw_models:
                if not isinstance(raw, Mapping):
                    continue
                model_id = str(raw.get("id", "")).strip()
                if not model_id:
                    continue
                raw_capabilities = raw.get("capabilities")
                discovered = _anthropic_model_capabilities(raw_capabilities)
                if isinstance(raw_capabilities, Mapping):
                    # A per-model capabilities object is authoritative. Keep
                    # transport primitives, then add only explicitly supported
                    # native inputs/features for this concrete model.
                    capabilities = tuple(
                        dict.fromkeys(
                            (
                                *(cap for cap in self._declared_capabilities if cap in {"chat", "streaming"}),
                                *discovered,
                            )
                        )
                    )
                else:
                    capabilities = tuple(dict.fromkeys((*self._declared_capabilities, *discovered)))
                self._model_capabilities[model_id] = capabilities
                models.append(
                    ProviderModelInfo(
                        model=model_id,
                        display_name=str(raw.get("display_name", "")).strip() or model_id,
                        capabilities=capabilities,
                    )
                )
            if not bool(payload.get("has_more", False)):
                break
            after_id = str(payload.get("last_id", "")).strip()
            if not after_id:
                raise ProviderError("Anthropic indico paginacion sin last_id.")
        else:
            raise ProviderError("Anthropic excedio el limite defensivo de paginas de modelos.")
        return tuple(models)

    def generate(self, request: ModelRequest) -> ModelResponse:
        started = time.perf_counter()
        uploads: list[_RemoteUpload] = []
        result: ModelResponse | None = None
        primary_error: BaseException | None = None
        cleanup_outcome = _CleanupOutcome()
        cleanup_error: BaseException | None = None
        try:
            raise_if_cancelled()
            self._enforce_egress(purpose="anthropic_generate", grant=getattr(request, "egress_grant", None))
            messages = normalize_model_messages(request.messages)
            preflight = self._preflight_attachments(messages, request)
            raise_if_cancelled()
            payload = self._message_payload(request, messages, uploads, preflight)
            headers = self._headers(files_beta=bool(uploads), extra_headers=request.extra_headers)
            response = self._post(
                "/v1/messages",
                headers=headers,
                json_payload=payload,
                stream=request.stream_callback is not None,
            )
            tracked_cb, get_ttft = self._track_ttft(started, request.stream_callback)
            if tracked_cb is None:
                try:
                    response_payload = self._json_or_error(response, operation="crear mensaje")
                finally:
                    response.close()
                raise_if_cancelled()
                content = _response_text(response_payload)
                tool_calls = _response_tool_calls(response_payload)
                finish_reason = _normalized_stop_reason(response_payload.get("stop_reason"))
                usage = _usage(response_payload.get("usage"))
            else:
                # Ola C1: los tool_use en streaming requieren acumular deltas
                # de input JSON; el caller usa el camino JSON para tools.
                content, usage = self._consume_stream(response, tracked_cb)
                tool_calls = ()
                finish_reason = ""
            if not content and not tool_calls:
                raise ProviderError("Anthropic respondio sin contenido de texto util.")
            result = ModelResponse(
                provider=self.name,
                alias=request.alias,
                model=request.model or self.model,
                content=content,
                latency_ms=self._elapsed_ms(started),
                prompt_tokens=usage[0],
                output_tokens=usage[1],
                raw={"transport": "stream" if tracked_cb is not None else "json"},
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                first_token_ms=get_ttft(),
            )
        except BaseException as exc:
            primary_error = exc
        finally:
            try:
                cleanup_outcome = self._cleanup_uploads(uploads)
            except BaseException as exc:
                cleanup_error = exc

        if primary_error is not None:
            cleanup_incomplete = bool(cleanup_outcome.failures or cleanup_error is not None)
            if cleanup_incomplete:
                add_exception_note_safely(
                    primary_error, "La limpieza remota Anthropic tambien fallo; consulte las actividades de egress."
                )
                add_exception_note_safely(
                    primary_error,
                    f"Tipos de fallo de cleanup: {cleanup_outcome.safe_summary()}.",
                )
                if isinstance(primary_error, ProviderError):
                    block_provider_fallback_safely(primary_error)
                # Cleanup nunca reemplaza la primaria del turno, incluso si la
                # primaria es una excepcion de control.
                raise primary_error
            if isinstance(primary_error, ProviderError):
                raise primary_error
            if isinstance(primary_error, Exception):
                raise ProviderError("La peticion a Anthropic fallo antes de completarse.") from primary_error
            raise primary_error
        if cleanup_error is not None:
            raise cleanup_error
        cleanup_control_error = cleanup_outcome.first_control_exception
        if cleanup_control_error is not None:
            add_exception_note_safely(
                cleanup_control_error,
                f"Se intentaron todas las compensaciones; tipos de fallo: {cleanup_outcome.safe_summary()}.",
            )
            raise cleanup_control_error
        if cleanup_outcome.failures:
            raise NonFallbackProviderError(
                f"Fallo visible de limpieza remota Anthropic: {cleanup_outcome.safe_summary()}. No se cambio de modelo."
            )
        assert result is not None
        return result

    def _message_payload(
        self,
        request: ModelRequest,
        normalized_messages: tuple[ModelMessage, ...],
        uploads: list[_RemoteUpload],
        preflight: dict[tuple[str, ...], _AttachmentPreflight],
    ) -> dict[str, object]:
        system_parts: list[str] = []
        late_context: list[str] = []
        messages: list[dict[str, object]] = []
        for message in normalized_messages:
            if message.role == "system":
                if messages:
                    # `system` despues del historial (layout tail): la API solo admite system al
                    # inicio, asi que se pliega en el siguiente mensaje user.
                    late_context.append(_system_text(message))
                else:
                    system_parts.append(_system_text(message))
                continue
            if message.role == "tool":
                # La API Anthropic exige que los tool_result viajen dentro de
                # mensajes user: el rol "tool" del contrato se transporta como
                # el siguiente mensaje user del wire.
                messages.append(
                    {
                        "role": "user",
                        "content": fold_late_context(
                            _tool_result_blocks(message), late_context, after_tool_results=True
                        ),
                    }
                )
                continue
            content: str | list[dict[str, object]] = self._message_content(message, request, uploads, preflight)
            if message.tool_calls:
                if isinstance(content, str):
                    content = [{"type": "text", "text": content}] if content else []
                else:
                    content = [block for block in content if block.get("type") != "text" or block.get("text")]
                content.extend(
                    {"type": "tool_use", "id": call.id, "name": call.name, "input": call.parsed_arguments()}
                    for call in message.tool_calls
                )
            if message.role == "user" and late_context:
                content = fold_late_context(content, late_context)
            messages.append({"role": message.role, "content": content})
        trailing = trailing_context_message(late_context)
        if trailing is not None:
            messages.append(trailing)
        if not messages:
            raise ProviderError("Anthropic requiere al menos un mensaje user o assistant.")
        payload: dict[str, object] = {
            "model": request.model or self.model,
            "max_tokens": max(1, request.max_output_tokens or 4096),
            "messages": messages,
            "stream": request.stream_callback is not None,
        }
        system_value = system_payload(system_parts, prompt_caching=request.prompt_caching)
        if system_value is not None:
            payload["system"] = system_value
        if request.prompt_caching:
            mark_history_breakpoint(messages)
        if request.tools:
            payload["tools"] = _anthropic_tools_payload(request.tools)
            tool_choice = _anthropic_tool_choice(request.tool_choice)
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        payload.update(
            _safe_advanced_payload(
                request,
                discovered_capabilities=self._model_capabilities.get(request.model or self.model),
            )
        )
        return payload

    def _message_content(
        self,
        message: ModelMessage,
        request: ModelRequest,
        uploads: list[_RemoteUpload],
        preflight: dict[tuple[str, ...], _AttachmentPreflight],
    ) -> str | list[dict[str, object]]:
        if isinstance(message.content, str):
            return message.content
        blocks: list[dict[str, object]] = []
        for part in message.content:
            if isinstance(part, TextContent):
                blocks.append({"type": "text", "text": part.text})
            elif isinstance(part, AttachmentContent):
                blocks.append(self._attachment_block(part, request, uploads, preflight))
        if not blocks:
            raise ProviderError("El mensaje estructurado no contiene bloques utilizables.")
        return blocks

    def _attachment_block(
        self,
        part: AttachmentContent,
        request: ModelRequest,
        uploads: list[_RemoteUpload],
        preflight: dict[tuple[str, ...], _AttachmentPreflight],
    ) -> dict[str, object]:
        approved = preflight[_attachment_key(part)]
        if part.delivery is AttachmentDelivery.FILES:
            file_block = self._files_attachment_block(part, uploads, approved)
            if file_block is not None:
                return file_block
        return self._inline_attachment_block(part, approved.metadata)

    def _inline_attachment_block(
        self,
        part: AttachmentContent,
        metadata: AttachmentDeliveryMetadata,
    ) -> dict[str, object]:
        limit = 10 * 1024 * 1024 if part.kind is ModelContentKind.IMAGE else 32 * 1024 * 1024
        if metadata.size_bytes > limit:
            raise NonFallbackProviderError(
                "El adjunto supera el limite inline; usa Files con aprobacion o extraccion local."
            )
        with self._verified_attachment_stream(part, metadata) as source:
            raw = source.stream.read(limit + 1)
            if len(raw) != source.size_bytes or len(raw) > limit:
                raise NonFallbackProviderError("El stream del adjunto no coincide con su tamano autoritativo.")
            source_type = "image" if part.kind is ModelContentKind.IMAGE else "document"
            return {
                "type": source_type,
                "source": {
                    "type": "base64",
                    "media_type": source.media_type,
                    "data": base64.b64encode(raw).decode("ascii"),
                },
            }

    def _files_attachment_block(
        self,
        part: AttachmentContent,
        uploads: list[_RemoteUpload],
        approved: _AttachmentPreflight,
    ) -> dict[str, object]:
        assert self.egress_port is not None
        assert self.attachment_port is not None
        metadata = approved.metadata
        egress_request = approved.request
        upload_headers = self._headers(files_beta=True)
        with self._verified_attachment_stream(part, metadata) as source:
            self.egress_port.record(_egress_activity(egress_request, "bytes_verified"))
            file_id = self._upload_file(
                source.stream,
                source.display_name,
                source.media_type,
                egress_request,
                headers=upload_headers,
            )
            upload = _RemoteUpload(file_id=file_id, request=egress_request)
            uploads.append(upload)
            self.egress_port.record(_egress_activity(egress_request, "upload_completed", remote_file_id=file_id))
            # The remote id is now tracked, so cancellation can safely unwind
            # through generate() and still execute compensating deletion.
            raise_if_cancelled()
            source_type = "image" if part.kind is ModelContentKind.IMAGE else "document"
            return {"type": source_type, "source": {"type": "file", "file_id": file_id}}

    @contextmanager
    def _verified_attachment_stream(
        self,
        part: AttachmentContent,
        expected: AttachmentDeliveryMetadata,
    ) -> Iterator[AttachmentDeliveryStream]:
        """Spool and hash bytes locally before any provider contact."""

        assert self.attachment_port is not None
        with self.attachment_port.open_stream(
            attachment_id=part.attachment_id,
            conversation_id=part.conversation_id,
            expected=expected,
        ) as source:
            _assert_same_attachment(expected, source)
            digest = hashlib.sha256()
            size_bytes = 0
            with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as spool:
                while True:
                    chunk = source.stream.read(64 * 1024)
                    if not chunk:
                        break
                    if not isinstance(chunk, bytes):
                        raise NonFallbackProviderError("El stream del adjunto devolvio bytes invalidos.")
                    size_bytes += len(chunk)
                    if size_bytes > expected.size_bytes:
                        raise NonFallbackProviderError("El adjunto crecio despues de aprobarse.")
                    digest.update(chunk)
                    spool.write(chunk)
                if size_bytes != expected.size_bytes or digest.hexdigest() != expected.sha256.lower():
                    raise NonFallbackProviderError(
                        "Los bytes del adjunto cambiaron despues de aprobarse (sha256 o tamano)."
                    )
                latest = self.attachment_port.describe(
                    attachment_id=part.attachment_id,
                    conversation_id=part.conversation_id,
                )
                _assert_same_attachment(expected, latest)
                spool.seek(0)
                yield AttachmentDeliveryStream(
                    sha256=expected.sha256,
                    size_bytes=expected.size_bytes,
                    media_type=expected.media_type,
                    display_name=expected.display_name,
                    stream=spool,
                )

    def _preflight_attachments(
        self,
        messages: tuple[ModelMessage, ...],
        request: ModelRequest,
    ) -> dict[tuple[str, ...], _AttachmentPreflight]:
        attachments: list[AttachmentContent] = []
        for message in messages:
            if isinstance(message.content, str):
                continue
            message_attachments = [part for part in message.content if isinstance(part, AttachmentContent)]
            if message.role == "system" and message_attachments:
                raise ProviderError("Anthropic no admite adjuntos en el mensaje system.")
            attachments.extend(message_attachments)
        if not attachments:
            return {}
        if self.attachment_port is None:
            raise NonFallbackProviderError("No hay AttachmentDeliveryPort conectado para resolver el adjunto.")
        if self.egress_port is None:
            raise NonFallbackProviderError("No hay EgressDecisionPort conectado para adjuntos Anthropic.")
        bindings: dict[tuple[str, ...], AttachmentBinding] = {}
        for binding in request.attachment_bindings:
            key = binding.key
            previous = bindings.get(key)
            if previous is not None and previous != binding:
                raise NonFallbackProviderError("Bindings inconsistentes para el mismo adjunto Anthropic.")
            bindings[key] = binding

        prepared: dict[tuple[str, ...], _AttachmentPreflight] = {}
        for part in attachments:
            capability = "image" if part.kind is ModelContentKind.IMAGE else "pdf"
            model_capabilities = self._model_capabilities.get(
                request.model or self.model,
                self._declared_capabilities,
            )
            if capability not in model_capabilities:
                raise NonFallbackProviderError(
                    f"El target Anthropic seleccionado no declara capacidad {capability}. No se hizo egreso."
                )
            if part.delivery is AttachmentDelivery.FILES and "files" not in model_capabilities:
                raise NonFallbackProviderError("Anthropic Files no esta disponible para este target.")
            current_metadata = self.attachment_port.describe(
                attachment_id=part.attachment_id,
                conversation_id=part.conversation_id,
            )
            key = _attachment_key(part)
            binding = bindings.get(key)
            if request.attachment_bindings and binding is None:
                raise NonFallbackProviderError("El request no contiene el binding aprobado de todos sus adjuntos.")
            if binding is not None:
                if binding.content != part:
                    raise NonFallbackProviderError("El descriptor del adjunto cambio despues de aprobarse.")
                metadata = binding.metadata
                _assert_same_attachment(metadata, current_metadata)
            else:
                metadata = current_metadata
            _validate_attachment_metadata(part, metadata.media_type, metadata.size_bytes)
            delivery = "files" if part.delivery is AttachmentDelivery.FILES else "inline"
            egress_request = EgressRequest(
                attachment_id=part.attachment_id,
                conversation_id=part.conversation_id,
                provider=self.name,
                model=request.model or self.model,
                endpoint=self.base_url,
                purpose=part.purpose,
                retention=part.retention,
                sha256=metadata.sha256,
                size_bytes=metadata.size_bytes,
                media_type=metadata.media_type,
                display_name=metadata.display_name,
                permission_mode=PermissionMode.parse(request.permission_mode),
                operation_id=request.operation_id,
                delivery=delivery,
            )
            current = prepared.get(key)
            if current is not None and current.metadata != metadata:
                raise NonFallbackProviderError("Metadata inconsistente para el mismo adjunto Anthropic.")
            prepared[key] = _AttachmentPreflight(egress_request, metadata)
        if request.attachment_bindings and set(bindings) != set(prepared):
            raise NonFallbackProviderError("El request contiene bindings que no corresponden a sus adjuntos.")
        decisions = self.egress_port.decide_many(tuple(item.request for item in prepared.values()))
        if len(decisions) != len(prepared):
            raise NonFallbackProviderError("EgressDecisionPort devolvio un batch incompleto.")
        blocked = [decision for decision in decisions if decision.disposition is EgressDisposition.BLOCK]
        if blocked:
            raise NonFallbackProviderError("La politica bloqueo adjuntos Anthropic antes del contacto.")
        pending = [
            (item.request, decision)
            for item, decision in zip(prepared.values(), decisions, strict=True)
            if decision.requires_approval
        ]
        if pending:
            raise EgressApprovalRequired(
                tuple(item[0] for item in pending),
                tuple(item[1] for item in pending),
            )
        if not all(decision.allowed for decision in decisions):
            raise NonFallbackProviderError("EgressDecisionPort devolvio un batch invalido.")
        return prepared

    def _upload_file(
        self,
        stream: IO[bytes],
        display_name: str,
        media_type: str,
        egress_request: EgressRequest,
        *,
        headers: dict[str, str],
    ) -> str:
        assert self.egress_port is not None
        filename = _safe_remote_filename(display_name, media_type)
        raise_if_cancelled()
        self.egress_port.record(_egress_activity(egress_request, "upload_started"))
        try:
            response = requests.post(
                f"{self.base_url}/v1/files",
                headers=headers,
                files={"file": (filename, stream, media_type)},
                timeout=self.timeout_seconds,
                allow_redirects=False,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            self.egress_port.record(_egress_activity(egress_request, "retention_unknown", detail="upload_timeout"))
            raise NonFallbackProviderError(
                "Anthropic Files no confirmo el upload; retencion remota desconocida y sin retry automatico."
            ) from exc
        except requests.RequestException as exc:
            self.egress_port.record(
                _egress_activity(egress_request, "retention_unknown", detail="upload_request_exception")
            )
            raise NonFallbackProviderError(
                "Anthropic Files no confirmo el upload; retencion remota desconocida y sin retry automatico."
            ) from exc
        try:
            if response.status_code in _FILES_UNAVAILABLE_STATUSES:
                self.egress_port.record(
                    _egress_activity(
                        egress_request,
                        "retention_unknown",
                        detail=f"upload_http_{response.status_code}",
                    )
                )
                raise NonFallbackProviderError(
                    "Anthropic Files no confirmo el upload "
                    f"(HTTP {response.status_code}); retencion remota desconocida."
                )
            if not 200 <= response.status_code < 300:
                self.egress_port.record(
                    _egress_activity(
                        egress_request,
                        "retention_unknown",
                        detail=f"upload_http_{response.status_code}",
                    )
                )
                raise NonFallbackProviderError(
                    "Anthropic Files no confirmo el upload "
                    f"(HTTP {response.status_code}); retencion remota desconocida."
                )
            try:
                payload = response.json()
            except ValueError as exc:
                self.egress_port.record(
                    _egress_activity(egress_request, "retention_unknown", detail="upload_invalid_json")
                )
                raise NonFallbackProviderError(
                    "Anthropic Files devolvio JSON invalido; retencion remota desconocida."
                ) from exc
            if not isinstance(payload, Mapping):
                self.egress_port.record(
                    _egress_activity(egress_request, "retention_unknown", detail="upload_invalid_payload")
                )
                raise NonFallbackProviderError(
                    "Anthropic Files devolvio una respuesta invalida; retencion remota desconocida."
                )
            file_id = str(payload.get("id", "")).strip()
            if not file_id or str(payload.get("type", "")) != "file":
                self.egress_port.record(
                    _egress_activity(egress_request, "retention_unknown", detail="upload_missing_file_id")
                )
                raise NonFallbackProviderError("Anthropic Files no confirmo file_id; retencion remota desconocida.")
            return file_id
        finally:
            response.close()

    def _cleanup_uploads(self, uploads: list[_RemoteUpload]) -> _CleanupOutcome:
        failures: list[_CleanupFailure] = []
        for upload in reversed(uploads):
            try:
                error = self._delete_remote_file(upload)
            except BaseException as exc:
                if isinstance(exc, _CleanupAuditError):
                    original = exc.original
                    if exc.activity_event == "delete_failed":
                        # The remote delete already failed before the audit sink
                        # interrupted. Preserve both independent outcomes.
                        failures.append(_CleanupFailure(_CleanupFailureKind.DELETE_NOT_CONFIRMED))
                    audit_kind = (
                        _CleanupFailureKind.AUDIT_EXCEPTION
                        if isinstance(original, Exception)
                        else _CleanupFailureKind.AUDIT_INTERRUPTED
                    )
                    failures.append(_CleanupFailure(audit_kind, original))
                    continue
                kind = _delete_cleanup_failure_kind(exc)
                failures.append(_CleanupFailure(kind, exc))
                try:
                    assert self.egress_port is not None
                    self.egress_port.record(_egress_activity(upload.request, "delete_failed", detail=kind.value))
                except BaseException as audit_exc:
                    audit_kind = (
                        _CleanupFailureKind.AUDIT_EXCEPTION
                        if isinstance(audit_exc, Exception)
                        else _CleanupFailureKind.AUDIT_INTERRUPTED
                    )
                    failures.append(_CleanupFailure(audit_kind, audit_exc))
                continue
            if error:
                # The concrete detail was already recorded by
                # _delete_remote_file. Keep the returned outcome bounded and
                # independent of exception messages or remote IDs.
                failures.append(_CleanupFailure(_CleanupFailureKind.DELETE_NOT_CONFIRMED))
        return _CleanupOutcome(tuple(failures))

    def _delete_remote_file(self, upload: _RemoteUpload) -> str:
        try:
            headers = self._headers(files_beta=True)
        except ProviderError:
            self._record_cleanup_activity(_egress_activity(upload.request, "delete_failed", detail="credential"))
            return "delete bloqueado por credencial no disponible"
        for attempt in range(1, 4):
            try:
                response = requests.delete(
                    f"{self.base_url}/v1/files/{upload.file_id}",
                    headers=headers,
                    timeout=min(self.timeout_seconds, 15),
                    allow_redirects=False,
                )
            except (requests.Timeout, requests.ConnectionError):
                if attempt < 3:
                    self._sleep(0.05 * attempt)
                    continue
                self._record_cleanup_activity(_egress_activity(upload.request, "delete_failed", detail="transport"))
                return "delete agotado por transporte"
            except requests.RequestException:
                self._record_cleanup_activity(_egress_activity(upload.request, "delete_failed", detail="request"))
                return "delete fallo antes de completarse"
            try:
                if response.status_code == 404:
                    self._record_cleanup_activity(_egress_activity(upload.request, "delete_absent"))
                    return ""
                if response.status_code in _DELETE_RETRY_STATUSES and attempt < 3:
                    self._sleep(_retry_delay(response, attempt))
                    continue
                if response.status_code != 200:
                    self._record_cleanup_activity(
                        _egress_activity(upload.request, "delete_failed", detail=f"http_{response.status_code}")
                    )
                    return f"delete HTTP {response.status_code}"
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                if (
                    not isinstance(payload, Mapping)
                    or payload.get("type") != "file_deleted"
                    or payload.get("id") != upload.file_id
                ):
                    self._record_cleanup_activity(
                        _egress_activity(upload.request, "delete_failed", detail="invalid_response")
                    )
                    return "delete sin confirmacion valida"
                self._record_cleanup_activity(_egress_activity(upload.request, "delete_confirmed"))
                return ""
            finally:
                response.close()
        return "delete agotado"

    def _record_cleanup_activity(self, activity: EgressActivity) -> None:
        try:
            assert self.egress_port is not None
            self.egress_port.record(activity)
        except BaseException as exc:
            raise _CleanupAuditError(exc, activity_event=activity.event) from exc

    def _consume_stream(
        self,
        response: requests.Response,
        callback: Callable[[str], None],
    ) -> tuple[str, tuple[int, int]]:
        pieces: dict[int, list[str]] = {}
        prompt_tokens = 0
        output_tokens = 0
        stopped = False
        try:
            if not 200 <= response.status_code < 300:
                self._raise_response_error(response, operation="streaming")
            for event_name, data in _iter_sse_events(response):
                raise_if_cancelled()
                try:
                    payload = json.loads(data)
                except ValueError as exc:
                    raise ProviderError("Anthropic devolvio JSON invalido durante el streaming.") from exc
                if not isinstance(payload, Mapping):
                    continue
                payload_type = str(payload.get("type", ""))
                if event_name and payload_type and event_name != payload_type:
                    raise ProviderError("Anthropic devolvio un evento SSE inconsistente.")
                if payload_type == "message_start":
                    message = payload.get("message")
                    if isinstance(message, Mapping):
                        prompt_tokens = _usage(message.get("usage"))[0]
                elif payload_type == "content_block_start":
                    index = _safe_int(payload.get("index"))
                    block = payload.get("content_block")
                    if isinstance(block, Mapping) and block.get("type") == "text":
                        text = str(block.get("text", ""))
                        if text:
                            pieces.setdefault(index, []).append(text)
                            callback(text)
                elif payload_type == "content_block_delta":
                    index = _safe_int(payload.get("index"))
                    delta = payload.get("delta")
                    if isinstance(delta, Mapping) and delta.get("type") == "text_delta":
                        text = str(delta.get("text", ""))
                        if text:
                            pieces.setdefault(index, []).append(text)
                            callback(text)
                elif payload_type == "message_delta":
                    usage = payload.get("usage")
                    if isinstance(usage, Mapping):
                        if any(
                            key in usage
                            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
                        ):
                            prompt_tokens = _input_usage(usage)
                        output_tokens = _safe_int(usage.get("output_tokens"), output_tokens)
                elif payload_type == "error":
                    error = payload.get("error")
                    error_type = _safe_error_type(error.get("type")) if isinstance(error, Mapping) else "api_error"
                    raise ProviderError(f"Anthropic interrumpio el stream ({error_type}).")
                elif payload_type == "message_stop":
                    stopped = True
        finally:
            response.close()
        raise_if_cancelled()
        if not stopped:
            raise ProviderError("El stream Anthropic termino antes de message_stop.")
        content = "".join("".join(pieces[index]) for index in sorted(pieces)).strip()
        return content, (prompt_tokens, output_tokens)

    def _enforce_egress(self, *, purpose: str, grant: EgressGrant | None = None) -> None:
        active = grant or EgressGrant(
            component="provider",
            destination=self.base_url,
            purpose=purpose,
            data_categories=("prompts", "prompt_text", "code_snippets", "file_paths", "tool_outputs", "repo_metadata"),
            expires_at=time.time() + 60.0,
        )
        allowed, reason = authorize_component_egress(
            active,
            privacy_strict=is_privacy_strict(),
            category="prompts",
            channel="provider",
            destination=self.base_url,
        )
        if not allowed:
            raise ProviderError(f"Egreso Anthropic bloqueado ({reason}).")

    def _headers(
        self,
        *,
        files_beta: bool = False,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        api_key = resolve_api_key(self.api_key_env)
        if not api_key:
            raise ProviderError(f"Falta la credencial '{self.api_key_env}' para Anthropic (env o /keys).")
        headers = {
            "Accept": "application/json",
            "anthropic-version": ANTHROPIC_API_VERSION,
            "x-api-key": api_key,
        }
        if files_beta:
            headers["anthropic-beta"] = ANTHROPIC_FILES_BETA
        if extra_headers:
            # Los headers del request ganan a los derivados (p. ej. el header
            # de prompt-cache del ModelCaller), pero jamas degradan la
            # credencial ni la version de API con un valor vacio.
            for name, value in extra_headers.items():
                header_name = str(name).strip()
                header_value = str(value)
                if not header_name:
                    continue
                if header_name.lower() in {"x-api-key", "anthropic-version"} and not header_value.strip():
                    continue
                for existing_name in list(headers):
                    if existing_name.lower() == header_name.lower():
                        del headers[existing_name]
                headers[header_name] = header_value
        return headers

    def _get(
        self,
        path: str,
        *,
        headers: dict[str, str],
        params: dict[str, str | int],
    ) -> requests.Response:
        raise_if_cancelled()
        try:
            response = requests.get(
                f"{self.base_url}{path}",
                headers=headers,
                params=params,
                timeout=min(self.timeout_seconds, 15),
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise ProviderError("Anthropic agoto el tiempo de espera al listar modelos.") from exc
        except requests.RequestException as exc:
            raise ProviderError("No se pudo contactar Anthropic para listar modelos.") from exc
        try:
            raise_if_cancelled()
        except OperationCancelled:
            response.close()
            raise
        return response

    def _post(
        self,
        path: str,
        *,
        headers: dict[str, str],
        json_payload: dict[str, object],
        stream: bool,
    ) -> requests.Response:
        headers = {**headers, "Content-Type": "application/json"}
        raise_if_cancelled()
        try:
            response = requests.post(
                f"{self.base_url}{path}",
                headers=headers,
                json=json_payload,
                timeout=self.timeout_seconds,
                stream=stream,
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise ProviderError("Anthropic agoto el tiempo de espera.") from exc
        except requests.ConnectionError as exc:
            raise ProviderError("No se pudo conectar con Anthropic.") from exc
        except requests.RequestException as exc:
            raise ProviderError("La peticion a Anthropic fallo antes de completarse.") from exc
        try:
            raise_if_cancelled()
        except OperationCancelled:
            response.close()
            raise
        return response

    def _json_or_error(
        self,
        response: requests.Response,
        *,
        operation: str,
        non_fallback: bool = False,
    ) -> dict[str, object]:
        if not 200 <= response.status_code < 300:
            self._raise_response_error(response, operation=operation, non_fallback=non_fallback)
        try:
            payload = response.json()
        except ValueError as exc:
            error_cls = NonFallbackProviderError if non_fallback else ProviderError
            raise error_cls(f"Anthropic devolvio JSON invalido al {operation}.") from exc
        if not isinstance(payload, dict):
            error_cls = NonFallbackProviderError if non_fallback else ProviderError
            raise error_cls(f"Anthropic devolvio una respuesta invalida al {operation}.")
        return payload

    @staticmethod
    def _raise_response_error(
        response: requests.Response,
        *,
        operation: str,
        non_fallback: bool = False,
    ) -> None:
        error_type = "http_error"
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if isinstance(payload, Mapping):
            error = payload.get("error")
            if isinstance(error, Mapping):
                error_type = _safe_error_type(error.get("type"))
        request_id = str(response.headers.get("request-id", "")).strip()
        request_ref = hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:12] if request_id else ""
        request_suffix = f", request_ref={request_ref}" if request_ref else ""
        error_cls = NonFallbackProviderError if non_fallback else ProviderError
        raise error_cls(f"Anthropic fallo al {operation} (HTTP {response.status_code}, {error_type}{request_suffix}).")


def _iter_sse_events(response: requests.Response) -> Iterator[tuple[str, str]]:
    event_name = ""
    data_lines: list[str] = []
    for raw_line in response.iter_lines(decode_unicode=True):
        line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
        line = line.rstrip("\r")
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
            event_name = ""
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        field, separator, value = line.partition(":")
        if not separator:
            continue
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event_name = value
        elif field == "data":
            data_lines.append(value)
    if data_lines:
        yield event_name, "\n".join(data_lines)


def _system_text(message: ModelMessage) -> str:
    if isinstance(message.content, str):
        return message.content
    if any(isinstance(part, AttachmentContent) for part in message.content):
        raise ProviderError("Anthropic no admite adjuntos en el mensaje system.")
    return "\n".join(part.text for part in message.content if isinstance(part, TextContent))


def _safe_advanced_payload(
    request: ModelRequest,
    *,
    discovered_capabilities: tuple[str, ...] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key in ("temperature", "top_p", "top_k", "stop_sequences"):
        if key in request.advanced:
            payload[key] = request.advanced[key]
    effort = str(request.reasoning_effort or "").strip().lower()
    if effort and effort != "none":
        if effort not in {"low", "medium", "high", "xhigh"}:
            raise ProviderError(f"ReasoningEffort no soportado por Anthropic: {effort!r}.")
        if discovered_capabilities is not None and f"effort:{effort}" not in discovered_capabilities:
            raise NonFallbackProviderError(
                f"El target Anthropic seleccionado no declara effort:{effort}. No se hizo egreso."
            )
        payload["output_config"] = {"effort": effort}
    return payload


def _response_text(payload: Mapping[str, object]) -> str:
    content = payload.get("content")
    if not isinstance(content, list):
        return ""
    pieces = [
        str(item.get("text", ""))
        for item in content
        if isinstance(item, Mapping) and item.get("type") == "text" and str(item.get("text", ""))
    ]
    return "".join(pieces).strip()


def _response_tool_calls(payload: Mapping[str, object]) -> tuple[ToolCall, ...]:
    """Extrae los bloques ``tool_use`` de una respuesta Anthropic.

    El ``input`` del modelo es NO confiable y viaja como texto JSON en
    :class:`ToolCall.arguments`; un bloque malformado se degrada a ``"{}"``
    en lugar de tumbar el turno.
    """

    content = payload.get("content")
    if not isinstance(content, list):
        return ()
    calls: list[ToolCall] = []
    for item in content:
        if not isinstance(item, Mapping) or item.get("type") != "tool_use":
            continue
        raw_input = item.get("input")
        try:
            arguments = json.dumps(raw_input) if isinstance(raw_input, Mapping) else "{}"
        except (TypeError, ValueError):
            arguments = "{}"
        calls.append(
            ToolCall(
                id=str(item.get("id", "") or ""),
                name=str(item.get("name", "") or ""),
                arguments=arguments,
            )
        )
    return tuple(calls)


def _normalized_stop_reason(value: object) -> str:
    """``stop_reason`` del wire normalizado al contrato (``""`` si no viene)."""

    reason = value.strip() if isinstance(value, str) else ""
    if not reason:
        return ""
    return "tool_calls" if reason == "tool_use" else reason


def _anthropic_tool_choice(choice: str) -> dict[str, str] | None:
    """Seleccion conservadora de tool para el wire Anthropic.

    ``"none"`` omite ``tool_choice`` (la API no tiene modo none); cualquier
    otro valor, incluido ``"auto"``, viaja como ``{"type": "auto"}``.
    """

    normalized = str(choice or "").strip().lower()
    if normalized == "none":
        return None
    return {"type": "auto"}


def _anthropic_tools_payload(tools: tuple[ToolDefinition, ...]) -> list[dict[str, object]]:
    """Serializa las ToolDefinition del contrato al formato /v1/messages."""

    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": dict(tool.parameters),
        }
        for tool in tools
    ]


def _tool_result_blocks(message: ModelMessage) -> list[dict[str, object]]:
    """Bloques Anthropic para un mensaje rol ``tool`` (viajan como user)."""

    if isinstance(message.content, str):
        return [{"type": "text", "text": message.content}]
    blocks: list[dict[str, object]] = []
    for part in message.content:
        if isinstance(part, ToolResultContent):
            blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": part.tool_call_id,
                    "content": part.content,
                    "is_error": part.is_error,
                }
            )
        elif isinstance(part, TextContent):
            blocks.append({"type": "text", "text": part.text})
    if not blocks:
        raise ProviderError("El mensaje de tool no contiene bloques utilizables.")
    return blocks


def _usage(value: object) -> tuple[int, int]:
    if not isinstance(value, Mapping):
        return (0, 0)
    return (_input_usage(value), _safe_int(value.get("output_tokens")))


def _input_usage(value: Mapping[object, object]) -> int:
    return sum(
        _safe_int(value.get(key)) for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )


def _safe_error_type(value: object) -> str:
    candidate = str(value or "").strip().lower()
    return candidate if candidate in _SAFE_ERROR_TYPES else "api_error"


def _anthropic_model_capabilities(value: object) -> tuple[str, ...]:
    capabilities: list[str] = []
    if not isinstance(value, Mapping):
        return tuple(capabilities)
    if _supported(value.get("files")):
        capabilities.append("files")
    if _supported(value.get("image_input")):
        capabilities.append("image")
    if _supported(value.get("pdf_input")):
        capabilities.append("pdf")
    effort = value.get("effort")
    if isinstance(effort, Mapping) and _supported(effort):
        for level in ("low", "medium", "high", "xhigh"):
            if _supported(effort.get(level)):
                capabilities.append(f"effort:{level}")
    if _supported(value.get("structured_outputs")):
        capabilities.append("structured_outputs")
    return tuple(capabilities)


def _supported(value: object) -> bool:
    return isinstance(value, Mapping) and value.get("supported") is True


def _validate_attachment_metadata(part: AttachmentContent, media_type: str, size_bytes: int) -> None:
    normalized = media_type.strip().lower()
    if part.kind is ModelContentKind.IMAGE and normalized not in _IMAGE_MEDIA_TYPES:
        raise NonFallbackProviderError("MIME de imagen no soportado por Anthropic.")
    if part.kind is ModelContentKind.PDF and normalized != "application/pdf":
        raise NonFallbackProviderError("El adjunto PDF no tiene MIME application/pdf autoritativo.")
    if size_bytes <= 0:
        raise NonFallbackProviderError("El adjunto esta vacio.")


def _assert_same_attachment(
    expected: AttachmentDeliveryMetadata,
    actual: AttachmentDeliveryMetadata,
) -> None:
    if (
        actual.sha256.lower() != expected.sha256.lower()
        or actual.size_bytes != expected.size_bytes
        or actual.media_type.lower() != expected.media_type.lower()
        or actual.display_name != expected.display_name
    ):
        raise NonFallbackProviderError("El adjunto cambio entre la aprobacion y la apertura del stream.")


def _attachment_key(part: AttachmentContent) -> tuple[str, ...]:
    return attachment_content_key(part)


def _safe_remote_filename(display_name: str, media_type: str) -> str:
    suffix = {
        "application/pdf": ".pdf",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
    }.get(media_type.lower(), ".bin")
    digest = hashlib.sha256(display_name.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"nexo-{digest}{suffix}"


def _egress_activity(
    request: EgressRequest,
    event: str,
    *,
    detail: str = "",
    remote_file_id: str = "",
) -> EgressActivity:
    remote_hash = hashlib.sha256(remote_file_id.encode("utf-8")).hexdigest() if remote_file_id else ""
    return EgressActivity(
        request_id=request.request_id,
        operation_id=request.operation_id,
        provider=request.provider,
        attachment_id=request.attachment_id,
        event=event,
        remote_file_hash=remote_hash,
        detail=detail,
    )


def _delete_cleanup_failure_kind(error: BaseException) -> _CleanupFailureKind:
    if isinstance(error, KeyboardInterrupt):
        return _CleanupFailureKind.DELETE_KEYBOARD_INTERRUPT
    if isinstance(error, GeneratorExit):
        return _CleanupFailureKind.DELETE_GENERATOR_EXIT
    if isinstance(error, SystemExit):
        return _CleanupFailureKind.DELETE_SYSTEM_EXIT
    if isinstance(error, Exception):
        return _CleanupFailureKind.DELETE_EXCEPTION
    return _CleanupFailureKind.DELETE_BASE_EXCEPTION


def _retry_delay(response: requests.Response, attempt: int) -> float:
    raw = str(response.headers.get("Retry-After", "")).strip()
    try:
        return min(1.0, max(0.0, float(raw)))
    except ValueError:
        return 0.05 * attempt


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _validated_base_url(value: str) -> str:
    normalized = str(value or DEFAULT_ANTHROPIC_BASE_URL).strip().rstrip("/")
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Anthropic base_url contiene un puerto invalido.") from exc
    has_unsafe_components = bool(
        parsed.username or parsed.password or parsed.params or parsed.query or parsed.fragment or parsed.path
    )
    if parsed.scheme == "https" and host == "api.anthropic.com" and port in {None, 443} and not has_unsafe_components:
        return normalized
    if parsed.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"} and not has_unsafe_components:
        return normalized
    raise ValueError("Anthropic base_url debe ser https://api.anthropic.com o loopback HTTP para pruebas.")
