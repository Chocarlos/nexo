from __future__ import annotations

from nexo.llm_providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    ToolCall,
)
from nexo.llm_providers.health import ProviderHealth


class _FakeProvider(ModelProvider):
    name = "fake"

    def __init__(
        self,
        *,
        alias: str,
        model: str,
        provider_name: str,
        endpoint: str,
        available: bool = True,
        response_text: str = '{"ok": true}',
        error: str = "provider unavailable",
        fail_generate: bool = False,
        latency_ms: int = 250,
        prompt_tokens: int = 24,
        output_tokens: int = 12,
        json_mode: bool = True,
        streaming: bool = False,
        tool_scripts: tuple[tuple[ToolCall, ...], ...] = (),
    ) -> None:
        self.alias = alias
        self.model = model
        self.name = provider_name
        self.endpoint = endpoint
        self.available = available
        self.response_text = response_text
        self.error = error
        self.fail_generate = fail_generate
        self.latency_ms = latency_ms
        self.prompt_tokens = prompt_tokens
        self.output_tokens = output_tokens
        self.json_mode = json_mode
        self.streaming = streaming
        # Ola C1: guion multi-turno de tool_calls. Cada generate() consume el
        # siguiente elemento; agotado el guion, responde sin tool_calls (texto
        # fijo). None como elemento = respuesta solo-texto en ese turno.
        self.tool_scripts = list(tool_scripts)
        self._tool_script_index = 0

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        return ProviderHealth(
            provider=self.name,
            alias=self.alias,
            available=self.available,
            endpoint=self.endpoint,
            model=self.model,
            latency_ms=self.latency_ms,
            error=None if self.available else self.error,
            capabilities=self._capabilities(),
        )

    def generate(self, request: ModelRequest) -> ModelResponse:
        if self.fail_generate:
            raise ProviderError(self.error)
        tool_calls: tuple[ToolCall, ...] = ()
        finish_reason = ""
        if self.tool_scripts:
            index = min(self._tool_script_index, len(self.tool_scripts) - 1)
            scripted = self.tool_scripts[index] or ()
            self._tool_script_index += 1
            tool_calls = tuple(scripted)
            if tool_calls:
                finish_reason = "tool_calls"
        return ModelResponse(
            provider=self.name,
            alias=request.alias,
            model=request.model or self.model,
            content=self.response_text,
            latency_ms=self.latency_ms,
            prompt_tokens=self.prompt_tokens,
            output_tokens=self.output_tokens,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )

    def supports_streaming(self) -> bool:
        return self.streaming

    def supports_json_mode(self) -> bool:
        return self.json_mode

    def supports_tools(self) -> bool:
        return bool(self.tool_scripts)

    def _capabilities(self) -> tuple[str, ...]:
        capabilities = ["chat"]
        if self.json_mode:
            capabilities.append("json_mode")
        if self.streaming:
            capabilities.append("streaming")
        if self.tool_scripts:
            capabilities.append("tools")
        return tuple(capabilities)


class FakeOllamaProvider(_FakeProvider):
    def __init__(self, *, alias: str = "local_default", model: str = "llama3", **kwargs) -> None:
        super().__init__(
            alias=alias,
            model=model,
            provider_name="ollama",
            endpoint="http://localhost:11434",
            streaming=True,
            **kwargs,
        )


class FakeLlamaCppProvider(_FakeProvider):
    def __init__(self, *, alias: str = "local_cpp", model: str = "qwen.gguf", **kwargs) -> None:
        super().__init__(
            alias=alias,
            model=model,
            provider_name="llamacpp",
            endpoint="http://127.0.0.1:8080",
            json_mode=True,
            **kwargs,
        )


class FakeOpenAICompatibleProvider(_FakeProvider):
    def __init__(self, *, alias: str = "cloud_fallback", model: str = "gpt-4.1-mini", **kwargs) -> None:
        super().__init__(
            alias=alias,
            model=model,
            provider_name="openai_compatible",
            endpoint="https://api.openai.com/v1",
            json_mode=True,
            **kwargs,
        )
