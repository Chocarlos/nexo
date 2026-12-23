from __future__ import annotations

import os
import time
from dataclasses import replace
from typing import Any

from nexo.ollama_client import (
    ChatResult,
    OllamaClient,
    OllamaClientError,
    OllamaThinkingUnsupportedError,
    OllamaToolsUnsupportedError,
)

from .base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    ToolCall,
)
from .effort_quirks import ollama_effort_payload
from .health import ProviderHealth
from .tool_history import native_chat_messages


class OllamaProvider(ModelProvider):
    name = "ollama"

    def __init__(self, *, alias: str, model: str, client: OllamaClient) -> None:
        self.alias = alias
        self.model = model
        self.client = client
        # Modelos que ya rechazaron `tools` con HTTP 400: dejan de recibirlas y el turno sigue como chat de texto.
        self._toolless_models: set[str] = set()
        # Idem para `think`: un modelo sin razonamiento (p. ej. qwen2.5) rechaza cualquier nivel de /effort.
        self._thinkless_models: set[str] = set()

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        started = time.perf_counter()
        try:
            # force atraviesa tambien la cache (negativa) de list_models: un force
            # que no mide la red de verdad seria un diagnostico mentiroso.
            models = self.client.list_models(force=force)
            available = self._has_model(self.model, models)
            error = None if available else f"modelo '{self.model}' no instalado"
            capabilities = ["chat", "streaming"]
            if available:
                try:
                    # Probe remains useful for diagnostics, but image is not
                    # executable through this provider's text-only wire yet.
                    self.client.show_model(self.model, force=force)
                except OllamaClientError:
                    error = "capacidades /api/show no disponibles"
            return ProviderHealth(
                provider=self.name,
                alias=self.alias,
                available=available,
                endpoint=self.client.base_url,
                model=self.model,
                latency_ms=self._elapsed_ms(started),
                error=error,
                capabilities=tuple(capabilities),
            )
        except OllamaClientError as exc:
            return ProviderHealth(
                provider=self.name,
                alias=self.alias,
                available=False,
                endpoint=self.client.base_url,
                model=self.model,
                latency_ms=self._elapsed_ms(started),
                error=str(exc),
                capabilities=("chat", "streaming"),
            )

    def generate(self, request: ModelRequest) -> ModelResponse:
        started = time.perf_counter()
        options, extra_payload = _ollama_payload_parts(request)
        messages = native_chat_messages(request.messages, ollama=True)
        model = request.model or self.model
        if request.tools and model in self._toolless_models:
            from nexo.text_tool_transport import generate_text

            return generate_text(self, request)
        tracked_cb, get_ttft = self._track_ttft(started, request.stream_callback)
        tracked_request = replace(request, stream_callback=tracked_cb) if tracked_cb is not None else request
        try:
            result, content = self._send(tracked_request, model, messages, options, extra_payload, _wire_tools(request))
        except OllamaToolsUnsupportedError as exc:
            if not request.tools:
                raise ProviderError(str(exc)) from exc
            # Modelo sin herramientas nativas (p. ej. llama3): se recuerda y la peticion sigue por transporte de texto.
            self._toolless_models.add(model)
            from nexo.text_tool_transport import generate_text

            return generate_text(self, request)
        except OllamaClientError as exc:
            raise ProviderError(str(exc)) from exc
        if result is not None:
            return ModelResponse(
                provider=self.name,
                alias=request.alias,
                model=model,
                content=result.content,
                latency_ms=self._elapsed_ms(started),
                prompt_tokens=result.prompt_tokens or self._approx_message_tokens(request.messages),
                output_tokens=result.output_tokens or self._approx_output_tokens(result.content),
                tool_calls=tuple(
                    ToolCall(id=call.id, name=call.name, arguments=call.arguments) for call in result.tool_calls
                ),
                finish_reason=result.finish_reason,
                first_token_ms=get_ttft(),
            )
        return ModelResponse(
            provider=self.name,
            alias=request.alias,
            model=model,
            content=content if result is None else result.content,
            latency_ms=self._elapsed_ms(started),
            prompt_tokens=self._approx_message_tokens(request.messages),
            output_tokens=self._approx_output_tokens(content if result is None else result.content),
            first_token_ms=get_ttft(),
        )

    def _send(
        self,
        request: ModelRequest,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, object],
        extra_payload: dict[str, object],
        wire_tools: list[dict[str, object]],
    ) -> tuple[ChatResult | None, str]:
        """Envia la peticion y degrada lo que el modelo rechaza con un 400 tipado: primero `tools`, luego `think`."""
        wants_tools = bool(wire_tools) and model not in self._toolless_models
        if model in self._thinkless_models:
            trimmed = _without_thinking(extra_payload)
            if trimmed is not None:
                extra_payload = trimmed
        # Cada rechazo quita algo que el cliente ya no vuelve a pedir: el bucle acaba en tres vueltas como mucho.
        while True:
            tools = wire_tools if wants_tools else []
            try:
                return self._dispatch(request, model, messages, options, extra_payload, tools)
            except OllamaToolsUnsupportedError:
                if not wants_tools:
                    raise
                # Modelo sin herramientas nativas (p. ej. llama3): se recuerda y generate
                # redirige la peticion al transporte de texto en vez de dejar caer las tools.
                self._toolless_models.add(model)
                raise
            except OllamaThinkingUnsupportedError:
                without_think = _without_thinking(extra_payload)
                if without_think is None:
                    raise
                # Modelo sin razonamiento (p. ej. qwen2.5): se recuerda y la peticion sigue sin `think`.
                self._thinkless_models.add(model)
                extra_payload = without_think

    def _dispatch(
        self,
        request: ModelRequest,
        model: str,
        messages: list[dict[str, Any]],
        options: dict[str, object],
        extra_payload: dict[str, object],
        wire_tools: list[dict[str, object]],
    ) -> tuple[ChatResult | None, str]:
        """Una peticion al cliente: (resultado detallado, texto). `tools` y streaming piden el detalle."""
        if wire_tools:
            result = self.client.chat_detailed(
                messages,
                model=model,
                max_output_tokens=request.max_output_tokens,
                options=options,
                extra_payload=extra_payload,
                json_mode=request.json_mode,
                tools=wire_tools,
                stream_callback=request.stream_callback,
            )
            return result, ""
        if request.stream_callback is None:
            content = self.client.chat(
                messages,
                model=model,
                max_output_tokens=request.max_output_tokens,
                options=options,
                extra_payload=extra_payload,
                json_mode=request.json_mode,
            )
            return None, content
        result = self.client.chat_detailed(
            messages,
            model=model,
            stream_callback=request.stream_callback,
            max_output_tokens=request.max_output_tokens,
            options=options,
            extra_payload=extra_payload,
            json_mode=request.json_mode,
        )
        return result, ""

    def supports_tools(self) -> bool:
        return self.model not in self._toolless_models

    def supports_streaming(self) -> bool:
        return True

    def capabilities(self) -> tuple[str, ...]:
        tools = ("tools",) if self.supports_tools() else ()
        return ("chat", "streaming", *tools, "effort:low", "effort:medium", "effort:high")

    @staticmethod
    def _has_model(model_name: str, available_models: tuple[str, ...]) -> bool:
        if model_name in available_models:
            return True
        return ":" not in model_name and f"{model_name}:latest" in available_models


def _wire_tools(request: ModelRequest) -> list[dict[str, object]]:
    """ToolDefinition -> wrapper function requerido por /api/chat de Ollama."""
    wire: list[dict[str, object]] = []
    for tool in request.tools:
        wire.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name[:128],
                    "description": tool.description[:1024],
                    "parameters": tool.parameters or {"type": "object", "properties": {}},
                },
            }
        )
    return wire[:64]  # presupuesto: el modelo no decide cuantas nos llegan


def _without_thinking(extra_payload: dict[str, object]) -> dict[str, object] | None:
    """Copia sin el `think` activo (true o un nivel); None si no habia. `think: false` lo acepta cualquier modelo."""
    if not extra_payload.get("think"):
        return None
    return {key: value for key, value in extra_payload.items() if key != "think"}


DEFAULT_KEEP_ALIVE = "10m"


def _default_keep_alive() -> str:
    """keep_alive por defecto: mantiene modelo y KV-cache cargados entre turnos (el default de Ollama es 5m).

    `NEXO_OLLAMA_KEEP_ALIVE` lo cambia; vacio o `default` deja el valor propio del servidor. Un
    `advanced.keep_alive` del perfil siempre tiene prioridad.
    """
    raw = os.getenv("NEXO_OLLAMA_KEEP_ALIVE")
    if raw is None:
        return DEFAULT_KEEP_ALIVE
    value = raw.strip()
    return "" if value.lower() in {"", "default"} else value


def _ollama_payload_parts(request: ModelRequest) -> tuple[dict[str, object], dict[str, object]]:
    options: dict[str, object] = {}
    extra_payload: dict[str, object] = {}
    for key, value in dict(request.advanced or {}).items():
        normalized = str(key)
        if normalized == "options" and isinstance(value, dict):
            options.update({str(item_key): item_value for item_key, item_value in value.items()})
        elif normalized in {"format", "keep_alive"}:
            extra_payload[normalized] = value
        else:
            options[normalized] = value
    if isinstance(request.extra_payload, dict):
        for key, value in request.extra_payload.items():
            normalized = str(key)
            if normalized == "options" and isinstance(value, dict):
                options.update({str(item_key): item_value for item_key, item_value in value.items()})
            elif normalized not in {"model", "messages", "stream"}:
                extra_payload[normalized] = value
    if "keep_alive" not in extra_payload:
        keep_alive = _default_keep_alive()
        if keep_alive:
            extra_payload["keep_alive"] = keep_alive
    # /effort viaja como `think` nativo; un think explicito del perfil gana.
    for key, value in (ollama_effort_payload(request.reasoning_effort) or {}).items():
        extra_payload.setdefault(key, value)
    return options, extra_payload
