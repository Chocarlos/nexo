from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import requests

from nexo.cancellation import raise_if_cancelled
from nexo.chat_streaming import StreamProtocolError, collect_ollama_stream, collect_openai_stream, iter_stream_lines
from nexo.models import _is_local_base_url, is_cloud_egress_provider
from nexo.redaction import redact_sensitive_text


def _assert_remote_provider_egress(
    provider_name: str,
    base_url: str,
    *,
    purpose: str,
    grant: object | None = None,
) -> None:
    if not base_url or not is_cloud_egress_provider(provider_name, base_url=base_url):
        return
    from nexo.egress_policy import EgressGrant, authorize_component_egress, is_privacy_strict

    strict = is_privacy_strict()
    if grant is None and strict:
        raise ChatClientError("Egreso bloqueado (privacy_strict).")
    dest = base_url
    if grant is None and str(base_url).strip().lower().startswith("http://") and not _is_local_base_url(base_url):
        dest = urlsplit(str(base_url).strip()).hostname or base_url
    active = (
        grant
        if isinstance(grant, EgressGrant)
        else EgressGrant(
            component="provider",
            destination=dest,
            purpose=purpose,
            data_categories=("prompts", "prompt_text"),
            expires_at=time.time() + 60.0,
        )
    )
    allowed, reason = authorize_component_egress(
        active,
        privacy_strict=strict,
        category="prompts",
        channel="provider",
        destination=dest,
    )
    if not allowed:
        raise ChatClientError(f"Egreso bloqueado ({reason}).")


def loopback_proxies(base_url: str) -> dict[str, str] | None:
    """Impide que un endpoint local herede proxies HTTP del entorno."""
    try:
        return {"no_proxy": "*"} if _is_local_base_url(base_url) else None
    except ValueError:
        return None


def request_with_loopback_proxies(
    request_fn: Callable[..., requests.Response],
    url: str,
    *,
    proxy_target: str | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Llama a requests pasando ``proxies={'no_proxy': '*'}`` solo en loopback.

    Omitir ``proxies=None`` en destinos cloud mantiene compatibilidad con stubs
    de prueba que no declaran ``**kwargs``.
    """
    proxies = loopback_proxies(url if proxy_target is None else proxy_target)
    if proxies is not None:
        return request_fn(url, proxies=proxies, **kwargs)
    return request_fn(url, **kwargs)


class ChatClientError(RuntimeError):
    """Error controlado al comunicarse con un provider de chat."""


class OllamaClientError(ChatClientError):
    """Error controlado al comunicarse con Ollama."""


class OllamaToolsUnsupportedError(OllamaClientError):
    """El modelo rechaza el campo `tools` (HTTP 400 «does not support tools»): la peticion puede seguir sin el."""


class OllamaThinkingUnsupportedError(OllamaClientError):
    """El modelo rechaza `think` (HTTP 400 «does not support thinking»): la peticion puede seguir sin el."""


def _response_body(response: requests.Response) -> str:
    try:
        return str(response.text).lower()
    except Exception:  # noqa: BLE001 - cuerpo ilegible: se trata como un 400 cualquiera
        return ""


def _rejects_tools(response: requests.Response) -> bool:
    """Ollama contesta 400 «<modelo> does not support tools» a los modelos sin herramientas nativas."""
    return "does not support tools" in _response_body(response)


def _rejects_thinking(response: requests.Response) -> bool:
    """Ollama contesta 400 «<modelo> does not support thinking» si se pide `think` a un modelo sin razonamiento."""
    return "does not support thinking" in _response_body(response)


@dataclass(frozen=True)
class OllamaModelInfo:
    model: str
    capabilities: tuple[str, ...] = ()
    family: str = ""
    parameter_size: str = ""
    quantization_level: str = ""
    context_length: int = 0
    template_digest: str = ""


@dataclass
class OllamaClient:
    base_url: str
    model: str
    timeout_seconds: int = 120
    _models_cache: tuple[float, tuple[str, ...]] | None = None
    # Cache negativa: (timestamp, mensaje) del ultimo fallo de list_models. Sin
    # ella, con Ollama caido cada healthcheck/turno repaga el timeout de conexion
    # completo (heartbeat de la TUI cada 2.5s, CommandContext en cada comando).
    _models_error_cache: tuple[float, str] | None = None
    _show_cache: dict[str, tuple[float, OllamaModelInfo]] = field(default_factory=dict, repr=False)
    _cache_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _cache_generation: int = field(default=0, repr=False)

    # Timeout propio de list_models: /api/tags responde en milisegundos; heredar
    # los 120s del chat convierte un Ollama colgado en una UI congelada.
    _LIST_MODELS_TIMEOUT_SECONDS = 5

    def for_endpoint(self, base_url: str) -> OllamaClient:
        endpoint = base_url.strip().rstrip("/")
        if not endpoint or endpoint == self.base_url.rstrip("/"):
            return self
        return OllamaClient(base_url=endpoint, model=self.model, timeout_seconds=self.timeout_seconds)

    def chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        *,
        stream_callback: Callable[[str], None] | None = None,
        max_output_tokens: int = 0,
        options: dict[str, object] | None = None,
        extra_payload: dict[str, object] | None = None,
        json_mode: bool = False,
    ) -> str:
        return self._chat(
            messages,
            model,
            stream_callback=stream_callback,
            max_output_tokens=max_output_tokens,
            options=options,
            extra_payload=extra_payload,
            json_mode=json_mode,
        )[0]

    def chat_detailed(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        *,
        max_output_tokens: int = 0,
        options: dict[str, object] | None = None,
        extra_payload: dict[str, object] | None = None,
        json_mode: bool = False,
        tools: list[dict[str, object]] | None = None,
        stream_callback: Callable[[str], None] | None = None,
    ) -> ChatResult:
        """Chat completo o incremental, conservando telemetria y tool_calls."""
        content, wire = self._chat(
            messages,
            model,
            stream_callback=stream_callback,
            max_output_tokens=max_output_tokens,
            options=options,
            extra_payload=extra_payload,
            json_mode=json_mode,
            tools=tools,
        )
        prompt_tokens = 0
        output_tokens = 0
        finish_reason = ""
        tool_calls: tuple[WireToolCall, ...] = ()
        if isinstance(wire, dict):
            prompt_eval = wire.get("prompt_eval_count")
            eval_count = wire.get("eval_count")
            if isinstance(prompt_eval, int) and not isinstance(prompt_eval, bool) and prompt_eval > 0:
                prompt_tokens = prompt_eval
            if isinstance(eval_count, int) and not isinstance(eval_count, bool) and eval_count > 0:
                output_tokens = eval_count
            # done_reason vive en la raiz del response de /api/chat (no en
            # message); algunos servidores lo omiten -> "".
            done_reason = wire.get("done_reason")
            if not isinstance(done_reason, str):
                message = wire.get("message")
                done_reason = message.get("done_reason") if isinstance(message, dict) else None
            if isinstance(done_reason, str):
                finish_reason = done_reason.strip()[:32]
            message = wire.get("message")
            tool_calls = _parse_ollama_tool_calls(message.get("tool_calls")) if isinstance(message, dict) else ()
        return ChatResult(
            content=content,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
            finish_reason=finish_reason,
            tool_calls=tool_calls,
        )

    def _chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None,
        *,
        stream_callback: Callable[[str], None] | None,
        max_output_tokens: int,
        options: dict[str, object] | None,
        extra_payload: dict[str, object] | None,
        json_mode: bool,
        tools: list[dict[str, object]] | None = None,
    ) -> tuple[str, dict[str, object] | None]:
        raise_if_cancelled()
        try:
            _assert_remote_provider_egress("ollama", self.base_url, purpose="ollama_chat")
        except ChatClientError as exc:
            raise OllamaClientError(str(exc)) from exc
        url = f"{self.base_url.rstrip('/')}/api/chat"
        use_stream = stream_callback is not None
        request_options = dict(options or {})
        if max_output_tokens > 0:
            request_options["num_predict"] = int(max_output_tokens)
        payload = {
            "model": model or self.model,
            "messages": messages,
            "stream": use_stream,
        }
        if request_options:
            payload["options"] = request_options
        if json_mode:
            payload["format"] = "json"
        if tools:
            # Ola C1: tools nativas del wire Ollama (JSON Schema en parameters).
            payload["tools"] = tools
        for key, value in dict(extra_payload or {}).items():
            normalized = str(key)
            if normalized in {"model", "messages", "stream", "options"}:
                continue
            payload[normalized] = value

        response: requests.Response | None = None
        try:
            response = request_with_loopback_proxies(
                requests.post,
                url,
                json=payload,
                timeout=self.timeout_seconds,
                stream=use_stream,
                allow_redirects=False,
            )
            raise_if_cancelled()
            if isinstance(response.status_code, int) and 300 <= response.status_code < 400:
                raise OllamaClientError("Ollama intento una redireccion de inferencia no autorizada.")
            try:
                response.raise_for_status()
            except requests.HTTPError as exc:
                status_code = exc.response.status_code if exc.response is not None else response.status_code
                if status_code == 404:
                    raise OllamaClientError(f"El modelo '{model or self.model}' no esta instalado en Ollama.") from exc
                if status_code >= 500:
                    raise OllamaClientError(
                        f"Ollama devolvio un error {status_code} del servidor para el modelo '{model or self.model}'."
                    ) from exc
                if status_code == 400 and tools and _rejects_tools(response):
                    raise OllamaToolsUnsupportedError(
                        f"El modelo '{model or self.model}' no admite herramientas nativas en Ollama."
                    ) from exc
                # `think: false` lo acepta cualquier modelo; solo un `think` activo (true o un nivel) puede ser el rechazo.
                if status_code == 400 and payload.get("think") and _rejects_thinking(response):
                    raise OllamaThinkingUnsupportedError(
                        f"El modelo '{model or self.model}' no admite razonamiento (think) en Ollama."
                    ) from exc
                raise OllamaClientError(
                    f"Ollama devolvio un error HTTP {status_code} para el modelo '{model or self.model}'."
                ) from exc
            if stream_callback is not None:
                data = collect_ollama_stream(iter_stream_lines(response.iter_content(chunk_size=1)), stream_callback)
            else:
                try:
                    data = response.json()
                except ValueError as exc:
                    snippet = redact_sensitive_text(response.text[:160].strip())
                    detail = f" Respuesta recibida: {snippet}" if snippet else ""
                    raise OllamaClientError("Ollama devolvio JSON invalido o no interpretable." + detail) from exc
            raise_if_cancelled()
            message = data.get("message", {}) if isinstance(data, dict) else {}
            content = message.get("content") if isinstance(message, dict) else ""
            tool_calls = _parse_ollama_tool_calls(message.get("tool_calls")) if isinstance(message, dict) else ()
            if not content and not tool_calls:
                raise OllamaClientError("Ollama respondio sin contenido util.")
            return (content or "").strip(), data
        except StreamProtocolError as exc:
            raise OllamaClientError(str(exc)) from exc
        except requests.Timeout as exc:
            raise OllamaClientError(
                f"Ollama agoto el tiempo de espera en {self.base_url} para el modelo '{model or self.model}'."
            ) from exc
        except requests.ConnectionError as exc:
            raise OllamaClientError(
                "No se pudo conectar con Ollama. Verifica que el servicio este activo "
                f"en {self.base_url} y que el modelo '{model or self.model}' exista."
            ) from exc
        except requests.RequestException as exc:
            raise OllamaClientError(
                f"La peticion a Ollama fallo antes de completarse para el modelo '{model or self.model}'."
            ) from exc
        finally:
            if response is not None:
                response.close()

    def list_models(self, *, force: bool = False, ttl_seconds: int = 15) -> tuple[str, ...]:
        now = time.time()
        with self._cache_lock:
            generation = self._cache_generation
            if not force and self._models_cache is not None and (now - self._models_cache[0]) < max(1, ttl_seconds):
                return self._models_cache[1]
            if (
                not force
                and self._models_error_cache is not None
                and (now - self._models_error_cache[0]) < max(1, ttl_seconds)
            ):
                raise OllamaClientError(self._models_error_cache[1])
        url = f"{self.base_url.rstrip('/')}/api/tags"
        raise_if_cancelled()
        try:
            _assert_remote_provider_egress("ollama", self.base_url, purpose="ollama_list_models")
        except ChatClientError as exc:
            raise OllamaClientError(str(exc)) from exc
        try:
            response = request_with_loopback_proxies(
                requests.get,
                url,
                timeout=min(self.timeout_seconds, self._LIST_MODELS_TIMEOUT_SECONDS),
                allow_redirects=False,  # A14: ni el catalogo sigue redirecciones
            )
            raise_if_cancelled()
            response.raise_for_status()
            payload = response.json()
        except requests.Timeout as exc:
            raise self._cache_models_error(
                now,
                f"Ollama agoto el tiempo de espera al listar modelos en {self.base_url}.",
                generation,
            ) from exc
        except requests.ConnectionError as exc:
            raise self._cache_models_error(
                now,
                f"No se pudo conectar con Ollama en {self.base_url}.",
                generation,
            ) from exc
        except requests.RequestException as exc:
            raise self._cache_models_error(now, "No se pudo listar modelos de Ollama.", generation) from exc
        except ValueError as exc:
            raise self._cache_models_error(
                now,
                "Ollama devolvio una lista de modelos invalida.",
                generation,
            ) from exc
        models = payload.get("models", [])
        if not isinstance(models, list):
            raise self._cache_models_error(
                now,
                "La respuesta de Ollama no contiene una lista valida de modelos.",
                generation,
            )
        names = tuple(
            str(item.get("name", "")).strip()
            for item in models
            if isinstance(item, dict) and str(item.get("name", "")).strip()
        )
        with self._cache_lock:
            if generation == self._cache_generation:
                self._models_cache = (now, names)
                self._models_error_cache = None
        return names

    def _cache_models_error(self, now: float, message: str, generation: int) -> OllamaClientError:
        with self._cache_lock:
            if generation == self._cache_generation:
                self._models_error_cache = (now, message)
        return OllamaClientError(message)

    def show_model(self, model: str, *, force: bool = False, ttl_seconds: int = 15) -> OllamaModelInfo:
        wanted = str(model or "").strip()
        if not wanted:
            raise OllamaClientError("Se requiere un modelo para consultar /api/show.")
        now = time.time()
        with self._cache_lock:
            generation = self._cache_generation
            cached = self._show_cache.get(wanted)
            if not force and cached is not None and (now - cached[0]) < max(1, ttl_seconds):
                return cached[1]
        raise_if_cancelled()
        try:
            _assert_remote_provider_egress("ollama", self.base_url, purpose="ollama_show_model")
        except ChatClientError as exc:
            raise OllamaClientError(str(exc)) from exc
        try:
            response = request_with_loopback_proxies(
                requests.post,
                f"{self.base_url.rstrip('/')}/api/show",
                proxy_target=self.base_url,
                json={"model": wanted, "verbose": False},
                timeout=min(self.timeout_seconds, self._LIST_MODELS_TIMEOUT_SECONDS),
                allow_redirects=False,
            )
            raise_if_cancelled()
            response.raise_for_status()
            payload = response.json()
        except requests.Timeout as exc:
            raise OllamaClientError(f"Ollama agoto el tiempo al consultar capacidades de '{wanted}'.") from exc
        except requests.ConnectionError as exc:
            raise OllamaClientError(f"No se pudo conectar con Ollama para consultar '{wanted}'.") from exc
        except requests.RequestException as exc:
            raise OllamaClientError(f"No se pudo consultar /api/show para '{wanted}'.") from exc
        except ValueError as exc:
            raise OllamaClientError("Ollama devolvio detalles de modelo invalidos.") from exc
        if not isinstance(payload, dict):
            raise OllamaClientError("Ollama devolvio detalles de modelo invalidos.")
        raw_capabilities = payload.get("capabilities", [])
        capabilities = (
            tuple(str(item).strip().lower() for item in raw_capabilities if str(item).strip())
            if isinstance(raw_capabilities, list)
            else ()
        )
        details = payload.get("details")
        details = details if isinstance(details, dict) else {}
        metadata = payload.get("model_info")
        architecture = metadata.get("general.architecture") if isinstance(metadata, dict) else None
        context_length = (
            metadata.get(f"{architecture}.context_length")
            if isinstance(architecture, str) and isinstance(metadata, dict)
            else None
        )
        template = payload.get("template")
        info = OllamaModelInfo(
            model=wanted,
            capabilities=capabilities,
            family=str(details.get("family", "")).strip(),
            parameter_size=str(details.get("parameter_size", "")).strip(),
            quantization_level=str(details.get("quantization_level", "")).strip(),
            context_length=context_length if type(context_length) is int and context_length > 0 else 0,
            template_digest=hashlib.sha256(template.encode("utf-8")).hexdigest() if isinstance(template, str) else "",
        )
        with self._cache_lock:
            if generation == self._cache_generation:
                self._show_cache[wanted] = (time.time(), info)
        return info

    def cached_model_info(self, model: str) -> OllamaModelInfo | None:
        """Return recent metadata without issuing an additional network request."""
        with self._cache_lock:
            cached = self._show_cache.get(model)
            return cached[1] if cached is not None and time.time() - cached[0] < 15 else None

    def invalidate_model_cache(self, model: str | None = None) -> None:
        """Invalidate tag/show caches after config changes or an Ollama pull."""

        with self._cache_lock:
            self._cache_generation += 1
            self._models_cache = None
            self._models_error_cache = None
            if model is None:
                self._show_cache.clear()
            else:
                self._show_cache.pop(str(model).strip(), None)

    def has_model(self, model: str, *, force: bool = False) -> bool:
        wanted = str(model or "").strip()
        if not wanted:
            return False
        names = self.list_models(force=force)
        if wanted in names:
            return True
        if ":" not in wanted and f"{wanted}:latest" in names:
            return True
        return False


@dataclass(frozen=True)
class WireToolCall:
    """Llamada a tool tal como viene del wire (input NO confiable).

    ``arguments`` es texto JSON en endpoints OpenAI-compatible y dict en el
    wire nativo de Ollama; aqui ya se normaliza a texto JSON. La conversion a
    ``ToolCall`` del contrato de providers vive en el provider (ollama_client
    no puede importar de llm_providers: import cycle).
    """

    id: str
    name: str
    arguments: str = ""


def _parse_ollama_tool_calls(raw: object) -> tuple[WireToolCall, ...]:
    """tool_calls del wire nativo de Ollama: message.tool_calls[].function.

    El wire de Ollama trae ``arguments`` como dict (no string) y el ``id`` es
    opcional segun version. Input NO confiable: acotado y sin crash.
    """
    if not isinstance(raw, list):
        return ()
    calls: list[WireToolCall] = []
    for item in raw[:16]:  # presupuesto: no confiamos en el origen
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = str(function.get("name", "") or "").strip()[:128]
        if not name:
            continue
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False)
        elif not isinstance(arguments, str):
            arguments = ""
        calls.append(
            WireToolCall(id=str(item.get("id", "") or "").strip()[:128], name=name, arguments=arguments[:20_000])
        )
    return tuple(calls)


@dataclass(frozen=True)
class ChatResult:
    """Respuesta de chat con telemetria del wire OpenAI (usage/finish_reason).

    ``prompt_tokens``/``output_tokens`` quedan en 0 cuando el endpoint no
    reporta ``usage`` (algunos compatibles no lo hacen): el caller decide si
    aproximar. ``finish_reason``/``tool_calls`` se parsean ya aqui para que el
    contrato de tool-calling (Ola C1) pueda consumirlos sin re-parsear el wire.
    """

    content: str
    prompt_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str = ""
    tool_calls: tuple[WireToolCall, ...] = ()


@dataclass(frozen=True)
class OpenAICompatibleClient:
    base_url: str
    api_key_env: str = ""
    timeout_seconds: int = 120
    require_api_key: bool = True

    def chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        max_output_tokens: int = 0,
        extra_headers: dict[str, str] | None = None,
        extra_payload: dict[str, object] | None = None,
        stream_callback: Callable[[str], None] | None = None,
    ) -> str:
        return self.chat_detailed(
            messages,
            model,
            max_output_tokens=max_output_tokens,
            extra_headers=extra_headers,
            extra_payload=extra_payload,
            stream_callback=stream_callback,
        ).content

    def chat_detailed(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        max_output_tokens: int = 0,
        extra_headers: dict[str, str] | None = None,
        extra_payload: dict[str, object] | None = None,
        tools: list[dict[str, object]] | None = None,
        tool_choice: str = "auto",
        stream_callback: Callable[[str], None] | None = None,
    ) -> ChatResult:
        raise_if_cancelled()
        if not self.base_url:
            raise ChatClientError("El provider compatible con OpenAI requiere un 'base_url' configurado.")
        _assert_remote_provider_egress("openai", self.base_url, purpose="openai_chat")
        if self.require_api_key and not self.api_key_env:
            raise ChatClientError("El provider cloud requiere indicar 'api_key_env'.")

        from nexo.credentials import resolve_api_key

        api_key = resolve_api_key(self.api_key_env)
        if self.api_key_env and not api_key:
            raise ChatClientError(
                f"Falta la credencial '{self.api_key_env}' para usar el provider cloud. "
                "Configura la variable de entorno o usa /keys set."
            )
        if self.require_api_key and not api_key:
            raise ChatClientError("El provider cloud requiere una API key disponible via variable de entorno o /keys.")

        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        if max_output_tokens > 0:
            payload["max_tokens"] = max_output_tokens
        if tools:
            # Ola C1: tools nativas del wire OpenAI (lista ya serializable).
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if extra_payload:
            payload.update(extra_payload)
        # The callback owns the transport mode; profile extras cannot desync it.
        payload["stream"] = stream_callback is not None
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if extra_headers:
            headers.update(extra_headers)

        response: requests.Response | None = None
        try:
            response = request_with_loopback_proxies(
                requests.post,
                self._endpoint_url(),
                proxy_target=self.base_url,
                json=payload,
                headers=headers,
                timeout=self.timeout_seconds,
                allow_redirects=False,
                stream=stream_callback is not None,
            )
            raise_if_cancelled()
            if isinstance(response.status_code, int) and 300 <= response.status_code < 400:
                raise ChatClientError("El provider intento una redireccion de inferencia no autorizada.")
            response.raise_for_status()
            if stream_callback is not None:
                body = collect_openai_stream(iter_stream_lines(response.iter_content(chunk_size=1)), stream_callback)
            else:
                body = response.json()
            raise_if_cancelled()
            content = self._extract_content(body)
            if not content and not self._extract_tool_calls(body):
                raise ChatClientError("El provider compatible con OpenAI respondio sin contenido util.")
            prompt_tokens, output_tokens = self._extract_usage(body)
            return ChatResult(
                content=content,
                prompt_tokens=prompt_tokens,
                output_tokens=output_tokens,
                finish_reason=self._extract_finish_reason(body),
                tool_calls=self._extract_tool_calls(body),
            )
        except StreamProtocolError as exc:
            raise ChatClientError(str(exc)) from exc
        except requests.RequestException as exc:
            detail = ""
            if exc.response is not None:
                if stream_callback is not None:
                    # Do not materialize an unbounded error body on a live stream.
                    try:
                        snippet = next(exc.response.iter_content(chunk_size=300), b"").decode("utf-8", errors="replace")
                    except requests.RequestException:
                        snippet = ""
                else:
                    snippet = exc.response.text[:300]
                detail = redact_sensitive_text(snippet.strip())
            suffix = f" Detalle: {detail}" if detail else ""
            raise ChatClientError(
                f"No se pudo completar la peticion al provider compatible con OpenAI configurado.{suffix}"
            ) from exc
        finally:
            if response is not None:
                response.close()

    def _endpoint_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    @staticmethod
    def _extract_usage(payload: dict[str, object]) -> tuple[int, int]:
        """usage del wire OpenAI: prompt_tokens/completion_tokens (int > 0).

        Endpoints que no reportan usage (o con valores no positivos) devuelven
        (0, 0): el caller conserva sus aproximaciones locales.
        """
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return (0, 0)
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if not isinstance(prompt, int) or isinstance(prompt, bool) or prompt <= 0:
            return (0, 0)
        if not isinstance(completion, int) or isinstance(completion, bool) or completion < 0:
            return (0, 0)
        return (prompt, completion)

    @staticmethod
    def _extract_finish_reason(payload: dict[str, object]) -> str:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        first = choices[0]
        if not isinstance(first, dict):
            return ""
        reason = first.get("finish_reason")
        if isinstance(reason, str):
            return reason.strip()[:32]
        return ""

    @staticmethod
    def _extract_tool_calls(payload: dict[str, object]) -> tuple[WireToolCall, ...]:
        """tool_calls del wire OpenAI: choices[0].message.tool_calls.

        Input NO confiable: ids/names/arguments se acotan (longitudes) y un
        bloque malformado se descarta en silencio (el caller valida antes de
        ejecutar; aqui solo transportamos).
        """
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return ()
        first = choices[0]
        if not isinstance(first, dict):
            return ()
        message = first.get("message")
        if not isinstance(message, dict):
            return ()
        raw_calls = message.get("tool_calls")
        if not isinstance(raw_calls, list):
            return ()
        calls: list[WireToolCall] = []
        for raw in raw_calls[:16]:  # presupuesto: no confiamos en el origen
            if not isinstance(raw, dict):
                continue
            call_id = str(raw.get("id", "") or "").strip()[:128]
            function = raw.get("function")
            if not isinstance(function, dict):
                continue
            name = str(function.get("name", "") or "").strip()[:128]
            if not name:
                continue
            arguments = function.get("arguments")
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments, ensure_ascii=False)
            elif not isinstance(arguments, str):
                arguments = ""
            calls.append(WireToolCall(id=call_id, name=name, arguments=arguments[:20_000]))
        return tuple(calls)

    @staticmethod
    def _extract_content(payload: dict[str, object]) -> str:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        first = choices[0]
        if not isinstance(first, dict):
            return ""
        message = first.get("message", {})
        if not isinstance(message, dict):
            return ""
        content = message.get("content", "")
        if isinstance(content, str):
            return content.strip()
        if not isinstance(content, list):
            return ""

        pieces: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                pieces.append(item.strip())
                continue
            if not isinstance(item, dict):
                continue
            text = item.get("text") or item.get("content") or item.get("value")
            if isinstance(text, str) and text.strip():
                pieces.append(text.strip())
        return "\n".join(pieces).strip()
