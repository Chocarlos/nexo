from __future__ import annotations

import time

import requests

from nexo.ollama_client import request_with_loopback_proxies
from nexo.redaction import redact_sensitive_text

from .base import ProviderError
from .health import ProviderHealth
from .openai_compatible_provider import OpenAICompatibleProvider

DEFAULT_LLAMACPP_BASE_URL = "http://127.0.0.1:8080"


class LlamaCppProvider(OpenAICompatibleProvider):
    name = "llamacpp"

    def __init__(
        self,
        *,
        alias: str,
        model: str,
        base_url: str = DEFAULT_LLAMACPP_BASE_URL,
        timeout_seconds: int = 120,
    ) -> None:
        super().__init__(
            alias=alias,
            model=model,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            require_api_key=False,
            provider_name=self.name,
        )

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        # El probe no cachea nada: force no cambia el comportamiento, pero la
        # firma respeta el contrato de ModelProvider.healthcheck.
        started = time.perf_counter()
        try:
            self._probe_llamacpp_endpoint()
            return ProviderHealth(
                provider=self.name,
                alias=self.alias,
                available=True,
                endpoint=self.base_url,
                model=self.model,
                latency_ms=self._elapsed_ms(started),
                error=None,
                capabilities=self.capabilities(),
            )
        except ProviderError as exc:
            return ProviderHealth(
                provider=self.name,
                alias=self.alias,
                available=False,
                endpoint=self.base_url,
                model=self.model,
                latency_ms=self._elapsed_ms(started),
                error=redact_sensitive_text(str(exc)),
                capabilities=self.capabilities(),
            )

    def _probe_llamacpp_endpoint(self) -> None:
        base = self.base_url.rstrip("/")
        endpoints: list[str] = []
        if base.endswith("/v1"):
            endpoints.extend((f"{base}/models", base[:-3] + "/health"))
        else:
            endpoints.extend((f"{base}/health", f"{base}/v1/models", f"{base}/models"))
        last_error = ""
        for endpoint in endpoints:
            try:
                response = request_with_loopback_proxies(
                    requests.get,
                    endpoint,
                    timeout=min(self.timeout_seconds, 5),
                    allow_redirects=False,
                )
                response.raise_for_status()
                if 300 <= response.status_code < 400:
                    last_error = "llama.cpp devolvio una redireccion inesperada"
                    continue
                return
            except requests.ConnectionError as exc:
                # Puerto cerrado / host inalcanzable: las demas rutas del MISMO
                # host:puerto fallaran igual; probarlas solo multiplica el coste
                # del healthcheck con el servidor caido.
                raise ProviderError(str(exc)) from exc
            except requests.RequestException as exc:
                last_error = str(exc)
        raise ProviderError(last_error or "llama.cpp no respondio")
