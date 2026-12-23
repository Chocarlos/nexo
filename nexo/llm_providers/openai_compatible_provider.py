from __future__ import annotations

import time

import requests

from nexo.credentials import resolve_api_key
from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict
from nexo.models import is_cloud_egress_provider
from nexo.ollama_client import ChatClientError, OpenAICompatibleClient, request_with_loopback_proxies
from nexo.redaction import redact_sensitive_text

from .base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    ProviderModelInfo,
    ToolCall,
)
from .effort_quirks import openai_compatible_effort_payload, provider_effort_capabilities
from .health import ProviderHealth
from .tool_history import native_chat_messages


class OpenAICompatibleProvider(ModelProvider):
    name = "openai_compatible"

    def __init__(
        self,
        *,
        alias: str,
        model: str,
        base_url: str,
        api_key_env: str = "",
        timeout_seconds: int = 120,
        require_api_key: bool = True,
        provider_name: str | None = None,
    ) -> None:
        self.alias = alias
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.timeout_seconds = timeout_seconds
        self.require_api_key = require_api_key
        self.provider_name = provider_name or self.name
        self.client = OpenAICompatibleClient(
            base_url=self.base_url,
            api_key_env=api_key_env,
            timeout_seconds=timeout_seconds,
            require_api_key=require_api_key,
        )

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        # El probe no cachea nada: force no cambia el comportamiento, pero la
        # firma respeta el contrato de ModelProvider.healthcheck.
        started = time.perf_counter()
        try:
            self._probe_models_endpoint()
            return ProviderHealth(
                provider=self.provider_name,
                alias=self.alias,
                available=True,
                endpoint=self.base_url,
                model=self.model,
                latency_ms=self._elapsed_ms(started),
                error=None,
                capabilities=self._capabilities(),
            )
        except ProviderError as exc:
            return ProviderHealth(
                provider=self.provider_name,
                alias=self.alias,
                available=False,
                endpoint=self.base_url,
                model=self.model,
                latency_ms=self._elapsed_ms(started),
                error=redact_sensitive_text(str(exc)),
                capabilities=self._capabilities(),
            )

    def _enforce_remote_egress(self, *, purpose: str, grant: EgressGrant | None = None) -> None:
        if not self.base_url or not is_cloud_egress_provider(self.provider_name, base_url=self.base_url):
            return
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
            raise ProviderError(f"Egreso OpenAI-compatible bloqueado ({reason}).")

    def generate(self, request: ModelRequest) -> ModelResponse:
        started = time.perf_counter()
        self._enforce_remote_egress(purpose="openai_compatible_generate", grant=getattr(request, "egress_grant", None))
        payload = dict(request.extra_payload or {})
        payload.update(self._advanced_payload(request))
        # /effort viaja al API solo si el proveedor declara parametro nativo
        # (tabla curada); un extra_payload explicito del perfil tiene prioridad.
        for key, value in (
            openai_compatible_effort_payload(self.provider_name, request.reasoning_effort) or {}
        ).items():
            payload.setdefault(key, value)
        messages = native_chat_messages(request.messages)
        json_mode = self._json_mode_setting(request)
        json_instruction_added = False
        if request.json_mode and self.supports_json_mode():
            has_json = any("json" in str(msg.get("content", "")).lower() for msg in messages)
            if not has_json:
                messages = [{"role": "system", "content": "Respond in valid JSON format."}, *messages]
                json_instruction_added = True
            # off = nunca response_format: la salida JSON se persigue solo con
            # la instruccion de prompt (endpoints que lo rechazan).
            if json_mode in {"on", "auto"}:
                payload.setdefault("response_format", {"type": "json_object"})
        wire_tools = self._wire_tools(request)
        tool_choice = str(request.tool_choice or "auto").strip().lower() or "auto"
        stream_emitted = False
        tracked_cb, get_ttft = self._track_ttft(started, request.stream_callback)

        def emit(text: str) -> None:
            nonlocal stream_emitted
            stream_emitted = True
            assert tracked_cb is not None
            tracked_cb(text)

        try:
            try:
                result = self.client.chat_detailed(
                    messages,
                    model=request.model or self.model,
                    max_output_tokens=request.max_output_tokens,
                    extra_headers=request.extra_headers,
                    extra_payload=payload or None,
                    tools=wire_tools or None,
                    tool_choice=tool_choice,
                    stream_callback=emit if tracked_cb is not None else None,
                )
            except ChatClientError as exc:
                # json_mode=auto: algunos endpoints compatibles rechazan
                # response_format (json_object). Degradar limpio a
                # instruccion de prompt y reintentar UNA sola vez.
                if (
                    json_mode == "auto"
                    and not stream_emitted
                    and "response_format" in payload
                    and self._looks_like_json_mode_rejection(str(exc))
                ):
                    payload.pop("response_format", None)
                    if not json_instruction_added:
                        messages = [{"role": "system", "content": "Respond in valid JSON format."}, *messages]
                    result = self.client.chat_detailed(
                        messages,
                        model=request.model or self.model,
                        max_output_tokens=request.max_output_tokens,
                        extra_headers=request.extra_headers,
                        extra_payload=payload or None,
                        tools=wire_tools or None,
                        tool_choice=tool_choice,
                        stream_callback=emit if tracked_cb is not None else None,
                    )
                else:
                    raise
        except Exception as exc:
            raise ProviderError(redact_sensitive_text(str(exc))) from exc
        return ModelResponse(
            provider=self.provider_name,
            alias=request.alias,
            model=request.model or self.model,
            content=result.content,
            latency_ms=self._elapsed_ms(started),
            # usage real del wire cuando el endpoint lo reporta; si no,
            # aproximaciones locales (algunos compatibles no mandan usage).
            prompt_tokens=result.prompt_tokens or self._approx_message_tokens(request.messages),
            output_tokens=result.output_tokens or self._approx_output_tokens(result.content),
            tool_calls=tuple(
                ToolCall(id=call.id, name=call.name, arguments=call.arguments) for call in result.tool_calls
            ),
            finish_reason=result.finish_reason,
            first_token_ms=get_ttft(),
        )

    def supports_tools(self) -> bool:
        return True

    def supports_streaming(self) -> bool:
        return True

    @staticmethod
    def _wire_tools(request: ModelRequest) -> list[dict[str, object]]:
        """ToolDefinition -> wire OpenAI ({type: function, function: {...}})."""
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

    def supports_json_mode(self) -> bool:
        return True

    @staticmethod
    def _json_mode_setting(request: ModelRequest) -> str:
        """advanced.json_mode del perfil: auto (default) | on | off.

        on = response_format siempre (falla si el endpoint no lo soporta);
        auto = response_format con degradacion limpia a instruccion de prompt;
        off = nunca response_format, solo instruccion de prompt.
        """
        raw = str(request.advanced.get("json_mode", "auto") or "auto").strip().lower()
        return raw if raw in {"auto", "on", "off"} else "auto"

    @staticmethod
    def _looks_like_json_mode_rejection(detail: str) -> bool:
        lowered = detail.lower()
        return "response_format" in lowered or "json_object" in lowered or "json mode" in lowered

    def capabilities(self) -> tuple[str, ...]:
        return self._capabilities()

    def list_models(self, *, egress_grant: EgressGrant | None = None) -> tuple[ProviderModelInfo, ...]:
        if not self.base_url:
            raise ProviderError("base_url faltante")
        self._enforce_remote_egress(purpose="openai_compatible_list_models", grant=egress_grant)
        base = self.base_url.rstrip("/")
        endpoints = [f"{base}/models"] if base.endswith("/v1") else [f"{base}/models", f"{base}/v1/models"]
        headers = self._probe_headers()
        last_error = ""
        for endpoint in endpoints:
            response: requests.Response | None = None
            try:
                response = request_with_loopback_proxies(
                    requests.get,
                    endpoint,
                    headers=headers,
                    timeout=min(self.timeout_seconds, 5),
                    allow_redirects=False,
                )
                response.raise_for_status()
                payload = response.json()
                raw_models = payload.get("data", []) if isinstance(payload, dict) else []
                if not isinstance(raw_models, list):
                    raise ProviderError("El endpoint /models devolvio un inventario invalido.")
                return tuple(
                    ProviderModelInfo(
                        model=str(item.get("id", "")).strip(),
                        display_name=str(item.get("name", item.get("id", ""))).strip(),
                        capabilities=self._capabilities(),
                    )
                    for item in raw_models
                    if isinstance(item, dict) and str(item.get("id", "")).strip()
                )
            except (requests.RequestException, ValueError, ProviderError) as exc:
                last_error = redact_sensitive_text(str(exc))
            finally:
                if response is not None:
                    response.close()
        raise ProviderError(last_error or "endpoint compatible con OpenAI no respondio")

    def _probe_models_endpoint(self) -> None:
        self.list_models()

    def _capabilities(self) -> tuple[str, ...]:
        capabilities = ["chat", "json_mode", "tools", "streaming", *provider_effort_capabilities(self.provider_name)]
        if self.require_api_key:
            capabilities.append("api_key")
        return tuple(capabilities)

    def _probe_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        api_key = resolve_api_key(self.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    @staticmethod
    def _advanced_payload(request: ModelRequest) -> dict[str, object]:
        payload: dict[str, object] = {}
        for key in ("temperature", "top_p", "top_k", "repeat_penalty", "seed"):
            if key in request.advanced:
                payload[key] = request.advanced[key]
        return payload
