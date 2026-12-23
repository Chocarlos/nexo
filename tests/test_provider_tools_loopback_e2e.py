"""Ola C1 (T-INTEGRACION-ARNES): E2E de tools con fake loopback real.

Un servidor HTTP loopback por wire (OpenAI chat/completions, Ollama /api/chat,
Anthropic /v1/messages) demuestra el camino completo request con tools ->
respuesta con tool_calls parseada para los 3 providers, sin mocks de
transporte: solo HTTP real contra 127.0.0.1.
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import ModelRequest, ToolDefinition
from nexo.llm_providers.ollama_provider import OllamaProvider
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.ollama_client import OllamaClient
from nexo.turn_tool_loop import TurnToolLoop, provider_step_caller

TOOLS = (
    ToolDefinition(
        name="read_file",
        description="Lee un archivo",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    ),
)


class _WireHandler(BaseHTTPRequestHandler):
    """Sirve el wire que toque segun el path; registra la request vista."""

    seen: dict[str, dict[str, object]] = {}

    def log_message(self, *args: object) -> None:
        return

    def _respond(self, body: dict[str, object], status: int = 200) -> None:
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        _WireHandler.seen[self.path] = payload
        messages = payload.get("messages", [])
        results = []
        calls = {}
        for message in messages:
            if message["role"] == "assistant":
                for call in message.get("tool_calls", []):
                    calls[call["id"]] = call["function"]["name"]
                if isinstance(message.get("content"), list):
                    calls.update(
                        (block["id"], block["name"]) for block in message["content"] if block.get("type") == "tool_use"
                    )
            if message["role"] == "tool":
                results.append(message)
            elif isinstance(message.get("content"), list):
                results.extend(block for block in message["content"] if block.get("type") == "tool_result")
        if results:
            if self.path.endswith("/api/chat"):
                matched = all(result.get("tool_name") in calls.values() for result in results)
            else:
                matched = all(result.get("tool_call_id", result.get("tool_use_id")) in calls for result in results)
            if not matched:
                self._respond({"error": "orphan tool result"}, 400)
                return
            if self.path.endswith("/api/chat"):
                self._respond({"message": {"content": "42"}, "done": True})
            elif self.path.endswith("/v1/messages"):
                self._respond({"content": [{"type": "text", "text": "42"}], "stop_reason": "end_turn"})
            else:
                self._respond({"choices": [{"message": {"content": "42"}, "finish_reason": "stop"}]})
            return
        if self.path.endswith("/chat/completions"):  # wire OpenAI
            self._respond(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_loop_1",
                                        "type": "function",
                                        "function": {"name": "read_file", "arguments": {"path": "nexo/core.py"}},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 21, "completion_tokens": 6},
                }
            )
        elif self.path.endswith("/api/chat"):  # wire Ollama
            self._respond(
                {
                    "message": {
                        "content": "",
                        "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "nexo/core.py"}}}],
                    },
                    "prompt_eval_count": 18,
                    "eval_count": 4,
                    "done_reason": "stop",
                }
            )
        elif self.path.endswith("/v1/messages"):  # wire Anthropic
            self._respond(
                {
                    "content": [
                        {"type": "text", "text": ""},
                        {
                            "type": "tool_use",
                            "id": "toolu_loop_1",
                            "name": "read_file",
                            "input": {"path": "nexo/core.py"},
                        },
                    ],
                    "stop_reason": "tool_use",
                    "usage": {"input_tokens": 15, "output_tokens": 5},
                }
            )
        else:
            self.send_error(404)


class ProviderToolsLoopbackE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        _WireHandler.seen = {}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _WireHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _request(self) -> ModelRequest:
        return ModelRequest(
            alias="e2e",
            model="m",
            messages=[{"role": "user", "content": "lee nexo/core.py"}],
            tools=TOOLS,
            tool_choice="auto",
        )

    def _assert_native_loop(self, provider):
        executed = []

        def execute(name, **kwargs):
            executed.append((name, kwargs))
            return SimpleNamespace(status="ok", output="42", blocked_reason="", requires_approval=False)

        outcome = TurnToolLoop(
            step_caller=provider_step_caller(provider), registry=SimpleNamespace(execute=execute)
        ).run([{"role": "user", "content": "Inspect nexo/core.py"}], TOOLS, max_iterations=2)
        self.assertEqual(outcome.stopped_reason, "completed", (outcome.tool_error, _WireHandler.seen))
        self.assertEqual(outcome.content, "42")
        self.assertEqual([name for name, _ in executed], ["read_file"])

    def test_openai_native_loop_has_matching_call_and_result(self):
        self._assert_native_loop(
            OpenAICompatibleProvider(alias="e2e", model="m", base_url=f"{self.base}/v1", require_api_key=False)
        )

    def test_ollama_native_loop_has_matching_call_and_result(self):
        self._assert_native_loop(
            OllamaProvider(
                alias="e2e", model="m", client=OllamaClient(base_url=self.base, model="m", timeout_seconds=5)
            )
        )

    def test_anthropic_native_loop_has_matching_call_and_result(self):
        with patch.dict("os.environ", {"NEXO_E2E_ANTHROPIC_KEY": "sk-e2e"}, clear=False):
            self._assert_native_loop(
                AnthropicProvider(
                    alias="e2e", model="claude-test", base_url=self.base, api_key_env="NEXO_E2E_ANTHROPIC_KEY"
                )
            )

    def test_openai_compatible_roundtrip(self) -> None:
        provider = OpenAICompatibleProvider(
            alias="e2e", model="m", base_url=f"{self.base}/v1", api_key_env="", require_api_key=False
        )
        response = provider.generate(self._request())

        sent = _WireHandler.seen["/v1/chat/completions"]
        self.assertEqual(sent["tools"][0]["function"]["name"], "read_file")
        self.assertEqual(sent["tool_choice"], "auto")
        self.assertEqual(response.tool_calls[0].id, "call_loop_1")
        self.assertEqual(response.tool_calls[0].parsed_arguments(), {"path": "nexo/core.py"})
        self.assertEqual(response.finish_reason, "tool_calls")
        self.assertEqual(response.prompt_tokens, 21)

    def test_ollama_roundtrip(self) -> None:
        provider = OllamaProvider(
            alias="e2e", model="m", client=OllamaClient(base_url=self.base, model="m", timeout_seconds=5)
        )
        response = provider.generate(self._request())

        sent = _WireHandler.seen["/api/chat"]
        self.assertEqual(sent["tools"][0]["type"], "function")
        self.assertEqual(sent["tools"][0]["function"]["name"], "read_file")
        self.assertIn("parameters", sent["tools"][0]["function"])
        self.assertEqual(response.tool_calls[0].name, "read_file")
        self.assertEqual(response.tool_calls[0].parsed_arguments(), {"path": "nexo/core.py"})
        self.assertEqual(response.prompt_tokens, 18)
        self.assertEqual(response.finish_reason, "stop")

    def test_anthropic_roundtrip(self) -> None:
        provider = AnthropicProvider(
            alias="e2e", model="claude-test", base_url=self.base, api_key_env="NEXO_E2E_ANTHROPIC_KEY"
        )
        with patch.dict("os.environ", {"NEXO_E2E_ANTHROPIC_KEY": "sk-e2e"}, clear=False):
            response = provider.generate(self._request())

        sent = _WireHandler.seen["/v1/messages"]
        self.assertEqual(sent["tools"][0]["name"], "read_file")
        self.assertEqual(sent["tool_choice"], {"type": "auto"})
        self.assertEqual(response.tool_calls[0].id, "toolu_loop_1")
        self.assertEqual(response.tool_calls[0].parsed_arguments(), {"path": "nexo/core.py"})
        self.assertEqual(response.finish_reason, "tool_calls")


class _NoThinkingOllamaHandler(BaseHTTPRequestHandler):
    """Ollama con un modelo sin razonamiento (como qwen2.5): rechaza cualquier `think` activo con su 400 real."""

    seen: list[dict[str, object]] = []

    def log_message(self, *args: object) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        _NoThinkingOllamaHandler.seen.append(payload)
        if payload.get("think"):
            status, body = 400, {"error": f'"{payload.get("model")}" does not support thinking'}
        else:
            status, body = 200, {"message": {"role": "assistant", "content": "hecho"}, "done": True}
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class OllamaThinkingRejectionLoopbackTests(unittest.TestCase):
    """HTTP real contra 127.0.0.1: el esfuerzo por defecto no rompe un modelo de Ollama sin razonamiento."""

    def setUp(self) -> None:
        _NoThinkingOllamaHandler.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _NoThinkingOllamaHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.provider = OllamaProvider(
            alias="e2e", model="qwen2.5:7b", client=OllamaClient(base_url=base, model="qwen2.5:7b", timeout_seconds=5)
        )

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _generate(self, effort: str) -> str:
        request = ModelRequest(
            alias="e2e",
            model="qwen2.5:7b",
            messages=[{"role": "user", "content": "hola"}],
            tools=TOOLS,
            reasoning_effort=effort,
        )
        return self.provider.generate(request).content

    def test_the_default_effort_degrades_to_a_chat_without_think(self) -> None:
        self.assertEqual(self._generate("medium"), "hecho")

        seen = _NoThinkingOllamaHandler.seen
        self.assertEqual([payload.get("think", "<ausente>") for payload in seen], ["medium", "<ausente>"])
        self.assertTrue(all(payload.get("tools") for payload in seen), "el reintento conserva las tools")

    def test_the_model_is_remembered_across_turns(self) -> None:
        self._generate("medium")
        self._generate("high")

        thinks = [payload.get("think", "<ausente>") for payload in _NoThinkingOllamaHandler.seen]
        self.assertEqual(thinks, ["medium", "<ausente>", "<ausente>"])

    def test_effort_none_is_accepted_without_a_retry(self) -> None:
        self.assertEqual(self._generate("none"), "hecho")

        self.assertEqual([payload.get("think") for payload in _NoThinkingOllamaHandler.seen], [False])


if __name__ == "__main__":
    unittest.main()
