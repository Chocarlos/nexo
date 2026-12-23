"""Pruebas reales de metricas, hardware, TTFT y validacion separada para I7.1."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import ModelProvider, ModelRequest, ModelResponse, ProviderError, ToolDefinition
from nexo.llm_providers.health import ProviderHealth
from nexo.llm_providers.llamacpp_provider import LlamaCppProvider
from nexo.llm_providers.ollama_provider import OllamaProvider
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.model_benchmark import (
    BenchmarkTaskSpec,
    probe_local_hardware,
    run_backend_benchmark,
    validate_local_json_schema,
)
from nexo.ollama_client import OllamaClient
from nexo.text_tool_transport import response_schema


def _start_streaming_server():
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/api/tags":
                self._write_json(200, {"models": [{"name": "llama3.2"}]})
                return
            if self.path in {"/models", "/v1/models"}:
                self._write_json(
                    200,
                    {
                        "data": [
                            {
                                "id": "claude-test",
                                "display_name": "Claude Test",
                                "capabilities": {"image_input": {"supported": True}},
                            },
                            {"id": "qwen.gguf"},
                            {"id": "gpt-4.1-mini"},
                        ]
                    },
                )
                return
            self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            stream = bool(payload.get("stream", False))
            if self.path == "/api/chat":
                if not stream:
                    self._write_json(
                        200,
                        {
                            "model": "llama3.2",
                            "message": {"role": "assistant", "content": '{"summary":"ok","risk":"low"}'},
                            "done": True,
                            "prompt_eval_count": 12,
                            "eval_count": 6,
                        },
                    )
                    return
                self._start_stream("application/x-ndjson")
                time.sleep(0.015)
                self._write_chunk(
                    json.dumps({"message": {"role": "assistant", "content": '{"summary":"stream"'}, "done": False})
                    + "\n"
                )
                time.sleep(0.025)
                self._write_chunk(
                    json.dumps(
                        {
                            "message": {"role": "assistant", "content": ',"risk":"low"}'},
                            "done": True,
                            "prompt_eval_count": 15,
                            "eval_count": 8,
                        }
                    )
                    + "\n"
                )
                return
            if self.path.endswith("/chat/completions"):
                if not stream:
                    self._write_json(
                        200,
                        {
                            "choices": [
                                {
                                    "message": {"content": '{"summary":"nonstream","risk":"low"}'},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                        },
                    )
                    return
                self._start_stream("text/event-stream")
                time.sleep(0.015)
                self._write_chunk('data: {"choices":[{"index":0,"delta":{"content":"{\\"summary\\":\\"sse\\""}}]}\n\n')
                time.sleep(0.025)
                self._write_chunk(
                    'data: {"choices":[{"index":0,"delta":{"content":",\\"risk\\":\\"low\\"}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":14,"completion_tokens":9}}\n\ndata: [DONE]\n\n'
                )
                return
            if self.path == "/v1/messages":
                if not stream:
                    self._write_json(
                        200,
                        {
                            "content": [{"type": "text", "text": '{"summary":"anth","risk":"low"}'}],
                            "usage": {"input_tokens": 10, "output_tokens": 6},
                            "stop_reason": "end_turn",
                        },
                    )
                    return
                self._start_stream("text/event-stream")
                self._write_chunk(
                    'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":13}}}\n\n'
                )
                time.sleep(0.015)
                self._write_chunk(
                    'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
                )
                self._write_chunk(
                    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"{\\"summary\\":\\"sse-anth\\""}}\n\n'
                )
                time.sleep(0.025)
                self._write_chunk(
                    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":",\\"risk\\":\\"low\\"}"}}\n\n'
                )
                self._write_chunk(
                    'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":8}}\n\n'
                )
                self._write_chunk('event: message_stop\ndata: {"type":"message_stop"}\n\n')
                return
            self.send_error(404)

        def _write_json(self, code: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _start_stream(self, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()

        def _write_chunk(self, text: str) -> None:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_providers_measure_ttft_only_on_stream_and_unknown_without_stream(monkeypatch) -> None:
    server, base_url = _start_streaming_server()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test-secret-123456789")
    try:
        ollama = OllamaProvider(
            alias="local_fast",
            model="llama3.2",
            client=OllamaClient(base_url=base_url, model="llama3.2"),
        )
        llamacpp = LlamaCppProvider(alias="local_cpp", model="qwen.gguf", base_url=base_url)
        oai = OpenAICompatibleProvider(
            alias="cloud_oai",
            model="gpt-4.1-mini",
            base_url=f"{base_url}/v1",
            api_key_env="OPENAI_API_KEY",
        )
        anth = AnthropicProvider(alias="cloud_fallback", model="claude-test", base_url=base_url)

        for provider, model in (
            (ollama, "llama3.2"),
            (llamacpp, "qwen.gguf"),
            (oai, "gpt-4.1-mini"),
            (anth, "claude-test"),
        ):
            no_stream = provider.generate(
                ModelRequest(alias=provider.alias, model=model, messages=[{"role": "user", "content": "hola"}])
            )
            assert no_stream.first_token_ms is None
            assert no_stream.ttft_status == "unknown"

            chunks: list[str] = []
            streamed = provider.generate(
                ModelRequest(
                    alias=provider.alias,
                    model=model,
                    messages=[{"role": "user", "content": "hola"}],
                    stream_callback=chunks.append,
                )
            )
            assert chunks
            assert streamed.ttft_status == "measured"
            assert streamed.first_token_ms is not None
            assert 0 <= streamed.first_token_ms <= streamed.latency_ms
    finally:
        server.shutdown()
        server.server_close()


class _StaticBenchmarkProvider(ModelProvider):
    name = "ollama"

    def __init__(self, responses: list[ModelResponse], *, streaming: bool = False) -> None:
        self._responses = list(responses)
        self._idx = 0
        self._streaming = streaming

    def healthcheck(self, *, force: bool = False) -> ProviderHealth:
        del force
        return ProviderHealth(
            provider=self.name, alias="a", available=True, endpoint="http://127.0.0.1:11434", model="m"
        )

    def supports_streaming(self) -> bool:
        return self._streaming

    def supports_json_mode(self) -> bool:
        return True

    def supports_tools(self) -> bool:
        return True

    def capabilities(self) -> tuple[str, ...]:
        return ("chat", "json_mode", "tools")

    def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        resp = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return resp


def test_benchmark_separates_syntax_schema_semantics_tasks_and_unknown_counters(tmp_path: Path) -> None:
    providers_map = {
        # Sintaxis OK, schema OK, pero valor semantico invalido ("...") en task_2 y sin usage counters en task_1
        "alias_a": _StaticBenchmarkProvider(
            [
                ModelResponse(
                    provider="ollama",
                    alias="alias_a",
                    model="m",
                    content="{malformed json}",
                    latency_ms=120,
                    prompt_tokens=0,
                    output_tokens=0,
                ),
                ModelResponse(
                    provider="ollama",
                    alias="alias_a",
                    model="m",
                    content='{"summary": "...", "risk": "bogus"}',
                    latency_ms=80,
                    prompt_tokens=20,
                    output_tokens=10,
                ),
                ModelResponse(
                    provider="ollama",
                    alias="alias_a",
                    model="m",
                    content='{"summary": "Parche validado", "risk": "low"}',
                    latency_ms=90,
                    prompt_tokens=25,
                    output_tokens=12,
                ),
            ]
        )
    }

    class _Registry:
        def aliases(self) -> tuple[str, ...]:
            return ("alias_a",)

        def resolve(self, alias: str):
            del alias
            return SimpleNamespace(
                alias="alias_a",
                provider="ollama",
                model="m",
                enabled=True,
                base_url="http://127.0.0.1:11434",
                max_context_tokens=8192,
                advanced={},
                runtime_blocker=lambda: "",
                output_budget_tokens=lambda: 256,
            )

    class _Providers:
        def get(self, alias: str):
            return providers_map.get(alias)

        def health_for_alias(self, alias: str):
            return providers_map[alias].healthcheck()

    tasks = [
        BenchmarkTaskSpec(task_id="syntax_bad", prompt="p1"),
        BenchmarkTaskSpec(task_id="semantic_bad", prompt="p2", allowed_risks=("low", "high")),
        BenchmarkTaskSpec(task_id="good", prompt="p3", allowed_risks=("low", "high")),
    ]
    payload = run_backend_benchmark(
        providers=_Providers(),
        registry=_Registry(),
        output_path=tmp_path / "bench.json",
        tasks=tasks,
    )
    entry = payload["aliases"]["alias_a"]  # type: ignore[index]
    assert entry["ttft_status"] == "unknown"
    assert entry["first_token_ms"] is None
    assert entry["json_valid_rate"] == pytest.approx(2 / 3, abs=0.01)
    assert entry["schema_valid_rate"] == pytest.approx(2 / 3, abs=0.01)
    assert entry["semantic_valid_rate"] == pytest.approx(1 / 3, abs=0.01)
    task_results = entry["task_results"]
    assert task_results["syntax_bad"]["counters_status"]["prompt_tokens"] == "unknown"
    assert task_results["syntax_bad"]["counters_status"]["output_tokens"] == "unknown"
    assert task_results["semantic_bad"]["json_valid"] is True
    assert task_results["semantic_bad"]["schema_valid"] is True
    assert task_results["semantic_bad"]["semantic_valid"] is False
    assert task_results["good"]["semantic_valid"] is True


def test_remote_schema_ref_is_rejected_and_hardware_probe_handles_missing_gpu(monkeypatch) -> None:
    ok, reason = validate_local_json_schema(
        {"type": "object", "properties": {"a": {"$ref": "https://evil.example/schema.json"}}}
    )
    assert ok is False
    assert "referencia remota" in reason.lower()

    tool = ToolDefinition(
        name="bad_tool",
        description="bad",
        parameters={"type": "object", "properties": {"x": {"$ref": "http://169.254.169.254/s.json"}}},
    )
    with pytest.raises(ProviderError, match="Referencia remota"):
        response_schema((tool,))

    monkeypatch.setattr("nexo.model_benchmark.shutil.which", lambda _name: None)
    hw = probe_local_hardware()
    assert hw["cpu_cores"] >= 1
    assert hw["ram_status"] in {"measured", "unknown"}
    assert hw["gpus"] == []
    assert hw["vram_status"] == "unknown"
