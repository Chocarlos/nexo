from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from nexo.activity import ActivityLogger
from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.llm_providers.base import ModelRequest, NonFallbackProviderError, ToolDefinition
from nexo.llm_providers.factory import ProviderRegistry
from nexo.llm_providers.ollama_provider import OllamaProvider
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.model_caller import ModelCaller
from nexo.models import ModelRegistry
from nexo.ollama_client import ChatClientError, OllamaClient, OpenAICompatibleClient


def _sse(payload):
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _frames(protocol, *, tools=False, complete=True):
    if protocol == "ollama":
        first = {"message": {"content": "Hola á" if not tools else ""}}
        last = {"done": True, "done_reason": "stop", "prompt_eval_count": 17, "eval_count": 3}
        if tools:
            first["message"]["tool_calls"] = [{"function": {"name": "read_file", "arguments": {"path": "á.py"}}}]
        else:
            last["message"] = {"content": "!"}
        return [json.dumps(first, ensure_ascii=False).encode() + b"\n"] + (
            [json.dumps(last).encode() + b"\n"] if complete else []
        )
    delta = {"content": "Hola á"}
    if tools:
        delta = {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call_a",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path":',
                    },
                }
            ]
        }
    first = _sse({"choices": [{"index": 0, "delta": delta}]})
    if not complete:
        return [first]
    more = {"tool_calls": [{"index": 0, "function": {"arguments": '"á.py"}'}}]} if tools else {"content": "!"}
    return [
        first,
        _sse({"choices": [{"index": 0, "delta": more}]}),
        _sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if tools else "stop"}]}),
        _sse({"choices": [], "usage": {"prompt_tokens": 17, "completion_tokens": 3}}),
        b"data: [DONE]\n\n",
    ]


@pytest.fixture
def wire_server():
    servers = []

    def start(protocol, *, tools=False, complete=True, hold=False):
        state = SimpleNamespace(seen=[], released=threading.Event(), delivered_before_final=False)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"models": [{"name": "m"}], "data": [{"id": "m"}]}).encode())

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state.seen.append((self.path, payload))
                self.send_response(200)
                self.send_header(
                    "Content-Type", "application/x-ndjson" if protocol == "ollama" else "text/event-stream"
                )
                self.end_headers()
                frames = _frames(protocol, tools=tools, complete=complete)
                try:
                    self.wfile.write(frames[0])
                    self.wfile.flush()
                    if hold:
                        state.delivered_before_final = state.released.wait(3)
                    for frame in frames[1:]:
                        self.wfile.write(frame)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread, state))
        state.base = f"http://127.0.0.1:{server.server_address[1]}"
        return state

    yield start
    for server, thread, state in servers:
        state.released.set()
        server.shutdown()
        server.server_close()
        thread.join(3)


def _caller(tmp_path, server, protocol, *, switching=False):
    settings = Settings(workspace_path=tmp_path, ollama_base_url=server.base, request_timeout_seconds=5)
    registry = ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": "manual",
                "default_backend": "local_default",
                "allow_runtime_switching": switching,
            },
            "local_default": {"provider": protocol, "model": "m", "base_url": f"{server.base}/v1"},
            "local_fast": {"provider": "ollama", "model": "m"},
            "cloud_fallback": {"provider": "none", "model": ""},
        },
        fallback_model="m",
    )
    client = OllamaClient(base_url=server.base, model="m", timeout_seconds=5)
    providers = ProviderRegistry.from_settings(settings, registry, ollama_client=client)
    return ModelCaller(
        client=client,
        settings=settings,
        model_registry=registry,
        providers=providers,
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )


@pytest.mark.parametrize("protocol", ["openai_compatible_local", "llamacpp", "ollama"])
def test_factory_and_public_caller_stream_before_server_finishes(tmp_path, wire_server, protocol):
    server = wire_server(protocol, hold=True)
    caller = _caller(tmp_path, server, protocol)
    seen = []

    def emit(text):
        seen.append(text)
        server.released.set()

    result = caller.call_model(
        [{"role": "user", "content": "hola"}],
        "local_default",
        stream_callback=emit,
        reasoning_effort=ReasoningEffort.HIGH,
    )
    assert seen == ["Hola á", "!"]
    assert result.response == "Hola á!"
    assert result.prompt_tokens == 17
    assert result.output_tokens == 3
    assert server.delivered_before_final
    assert len(server.seen) == 1
    assert server.seen[0][1]["stream"] is True
    if protocol == "ollama":
        assert server.seen[0][1]["think"] == "high"


@pytest.mark.parametrize("protocol", ["openai_compatible", "ollama"])
def test_http_tool_only_stream_returns_complete_calls_and_usage(wire_server, protocol):
    server = wire_server(protocol, tools=True)
    if protocol == "ollama":
        provider = OllamaProvider(alias="a", model="m", client=OllamaClient(base_url=server.base, model="m"))
    else:
        provider = OpenAICompatibleProvider(alias="a", model="m", base_url=f"{server.base}/v1", require_api_key=False)
    result = provider.generate(
        ModelRequest(
            alias="a",
            model="m",
            messages=[{"role": "user", "content": "read"}],
            tools=(ToolDefinition(name="read_file", description="read", parameters={"type": "object"}),),
            stream_callback=lambda _text: pytest.fail("arguments cannot be rendered as text"),
        )
    )
    assert result.content == ""
    assert result.tool_calls[0].name == "read_file"
    assert result.tool_calls[0].parsed_arguments() == {"path": "á.py"}
    assert result.prompt_tokens == 17
    assert result.output_tokens == 3
    sent = server.seen[0][1]
    assert sent["stream"] is True
    assert sent["tools"][0]["function"]["name"] == "read_file"


@pytest.mark.parametrize("protocol", ["openai_compatible_local", "llamacpp", "ollama"])
def test_real_http_eof_after_partial_text_cannot_fallback(tmp_path, wire_server, protocol):
    server = wire_server(protocol, complete=False)
    caller = _caller(tmp_path, server, protocol, switching=True)
    seen = []
    with pytest.raises(NonFallbackProviderError, match="no se ejecuto fallback"):
        caller.call_model([{"role": "user", "content": "hola"}], "local_default", stream_callback=seen.append)
    assert seen == ["Hola á"]
    assert len(server.seen) == 1


@pytest.mark.parametrize("protocol", ["openai", "ollama"])
@pytest.mark.parametrize("failure", ["invalid", "disconnect", "cancel", "callback", "redirect"])
def test_stream_connections_close_on_every_exit(monkeypatch, protocol, failure):
    response = MagicMock(status_code=302 if failure == "redirect" else 200)
    event = threading.Event()
    first = _frames(protocol)[0].splitlines()

    def lines(**_kwargs):
        yield from (line + b"\n" for line in first)
        # SSE needs an empty line after the data before emitting its callback.
        yield b"\n"
        if failure == "disconnect":
            raise requests.ConnectionError("secret-key")
        yield b"not-json\n" if protocol == "ollama" else b"data: not-json\n"
        yield b"\n"

    response.iter_content.side_effect = lines
    monkeypatch.setattr("nexo.ollama_client.requests.post", MagicMock(return_value=response))
    client = (
        OllamaClient(base_url="http://127.0.0.1:1", model="m")
        if protocol == "ollama"
        else OpenAICompatibleClient(base_url="http://127.0.0.1:1/v1", require_api_key=False)
    )

    def emit(_text):
        if failure == "cancel":
            event.set()
        if failure == "callback":
            raise RuntimeError("callback stopped")

    error = OperationCancelled if failure == "cancel" else RuntimeError if failure == "callback" else ChatClientError
    with cancellation_scope(event), pytest.raises(error) as exc:
        client.chat_detailed([{"role": "user", "content": "hola"}], model="m", stream_callback=emit)
    assert "secret-key" not in str(exc.value)
    response.close.assert_called_once()


def test_json_mode_retry_never_restarts_after_visible_delta():
    provider = OpenAICompatibleProvider(alias="a", model="m", base_url="http://127.0.0.1:1/v1", require_api_key=False)
    provider.client = MagicMock()
    seen = []

    def fail(*_args, **kwargs):
        kwargs["stream_callback"]("partial")
        raise ChatClientError("response_format error")

    provider.client.chat_detailed.side_effect = fail
    with pytest.raises(ChatClientError):
        provider.generate(
            ModelRequest(
                alias="a",
                model="m",
                messages=[],
                json_mode=True,
                stream_callback=seen.append,
            )
        )
    assert seen == ["partial"]
    assert provider.client.chat_detailed.call_count == 1


def test_legacy_caller_without_registered_provider_also_streams(tmp_path, wire_server):
    server = wire_server("openai", hold=True)
    caller = _caller(tmp_path, server, "openai_compatible_local")
    caller.providers.providers.pop("local_default")
    seen = []

    def emit(text):
        seen.append(text)
        server.released.set()

    content = caller.call_profile(
        [{"role": "user", "content": "hola"}],
        caller.model_registry.resolve("local_default"),
        stream_callback=emit,
    )
    assert content == "Hola á!"
    assert seen == ["Hola á", "!"]
    assert server.delivered_before_final


def test_http_stream_error_body_is_bounded_and_redacted(monkeypatch):
    response = MagicMock(status_code=400)
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    response.iter_content.return_value = iter([b"response_format sk-test-secret-1234567890abcdefghij", b"never-read"])
    monkeypatch.setattr("nexo.ollama_client.requests.post", MagicMock(return_value=response))
    client = OpenAICompatibleClient(base_url="http://127.0.0.1:1/v1", require_api_key=False)
    with pytest.raises(ChatClientError) as exc:
        client.chat_detailed([], model="m", stream_callback=lambda _text: None)
    assert "response_format" in str(exc.value)
    assert "sk-test-secret" not in str(exc.value)
    assert "never-read" not in str(exc.value)
    response.iter_content.assert_called_once_with(chunk_size=300)
    response.close.assert_called_once()
