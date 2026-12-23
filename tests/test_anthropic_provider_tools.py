"""Ola C1: contrato de tools nativas del provider Anthropic (suite aparte).

Cubre la serializacion de ``ModelRequest.tools``/``tool_choice`` al wire de
``/v1/messages``, el transporte de ``ToolResultContent`` como bloques
``tool_result`` en mensajes user, la extraccion de ``tool_use`` hacia
``ModelResponse.tool_calls`` y el merge de ``extra_headers`` en ``_headers``.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import MagicMock, patch

from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextContent,
    ToolDefinition,
    ToolResultContent,
)

_POST_TARGET = "nexo.llm_providers.anthropic_provider.requests.post"
_API_KEY = "sk-ant-tools-suite-1234567890"


def _provider() -> AnthropicProvider:
    return AnthropicProvider(alias="cloud_fallback", model="claude-test")


def _request(*, messages: object | None = None, **kwargs: object) -> ModelRequest:
    return ModelRequest(
        alias="cloud_fallback",
        model="claude-test",
        messages=messages or [ModelMessage(role="user", content="hola")],
        max_output_tokens=128,
        **kwargs,
    )


def _tools() -> tuple[ToolDefinition, ...]:
    return (
        ToolDefinition(
            name="get_weather",
            description="Clima actual de una ciudad",
            parameters={
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        ),
    )


def _json_response(payload: dict[str, object]) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    response.headers = {}
    return response


def _message_payload() -> dict[str, object]:
    return {
        "id": "msg_tools",
        "type": "message",
        "content": [{"type": "text", "text": "respuesta"}],
        "usage": {"input_tokens": 9, "output_tokens": 4},
    }


class AnthropicToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, {"ANTHROPIC_API_KEY": _API_KEY})
        env.start()
        self.addCleanup(env.stop)
        self.provider = _provider()

    def _generate(self, response_payload: dict[str, object], request: ModelRequest) -> tuple[ModelResponse, MagicMock]:
        with patch(_POST_TARGET, return_value=_json_response(response_payload)) as post:
            model_response = self.provider.generate(request)
        return model_response, post

    def test_supports_tools_and_capabilities_tag(self) -> None:
        self.assertTrue(self.provider.supports_tools())
        self.assertIn("tools", self.provider.capabilities())
        self.assertIn("chat", self.provider.capabilities())

    def test_payload_includes_tools_and_auto_tool_choice(self) -> None:
        _response, post = self._generate(_message_payload(), _request(tools=_tools()))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(
            payload["tools"],
            [
                {
                    "name": "get_weather",
                    "description": "Clima actual de una ciudad",
                    "input_schema": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                }
            ],
        )
        self.assertEqual(payload["tool_choice"], {"type": "auto"})

    def test_payload_omits_tool_choice_when_none(self) -> None:
        _response, post = self._generate(_message_payload(), _request(tools=_tools(), tool_choice="none"))
        payload = post.call_args.kwargs["json"]
        self.assertIn("tools", payload)
        self.assertNotIn("tool_choice", payload)

    def test_payload_omits_tools_when_request_has_none(self) -> None:
        _response, post = self._generate(_message_payload(), _request())
        payload = post.call_args.kwargs["json"]
        self.assertNotIn("tools", payload)
        self.assertNotIn("tool_choice", payload)

    def test_response_with_text_and_tool_use_blocks(self) -> None:
        wire = {
            "id": "msg_tools",
            "type": "message",
            "content": [
                {"type": "text", "text": "Consulto el clima."},
                {
                    "type": "tool_use",
                    "id": "toolu_01",
                    "name": "get_weather",
                    "input": {"city": "Lima", "unit": "C"},
                },
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 11, "output_tokens": 6},
        }
        response, _post = self._generate(wire, _request(tools=_tools()))
        self.assertEqual(response.content, "Consulto el clima.")
        self.assertEqual(len(response.tool_calls), 1)
        call = response.tool_calls[0]
        self.assertEqual((call.id, call.name), ("toolu_01", "get_weather"))
        self.assertEqual(json.loads(call.arguments), {"city": "Lima", "unit": "C"})
        self.assertEqual(call.parsed_arguments(), {"city": "Lima", "unit": "C"})

    def test_response_only_tool_use_finishes_with_tool_calls(self) -> None:
        wire = {
            "id": "msg_tools",
            "type": "message",
            "content": [
                {"type": "tool_use", "id": "toolu_02", "name": "search", "input": {"q": "nexo"}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 5, "output_tokens": 3},
        }
        response, _post = self._generate(wire, _request(tools=_tools()))
        self.assertEqual(response.content, "")
        self.assertEqual(response.finish_reason, "tool_calls")
        self.assertEqual(len(response.tool_calls), 1)
        self.assertEqual(response.tool_calls[0].parsed_arguments(), {"q": "nexo"})

    def test_tool_result_message_travels_as_user_tool_result_blocks(self) -> None:
        messages = [
            ModelMessage(role="assistant", content="Llamo la tool."),
            ModelMessage(
                role="tool",
                content=(
                    ToolResultContent(tool_call_id="toolu_01", content="18C"),
                    ToolResultContent(tool_call_id="toolu_02", content="boom", is_error=True),
                ),
            ),
            ModelMessage(role="user", content=(TextContent("Siguiente turno"),)),
        ]
        _response, post = self._generate(_message_payload(), _request(messages=messages, tools=_tools()))
        wire_messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual(
            wire_messages,
            [
                {"role": "assistant", "content": "Llamo la tool."},
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "toolu_01", "content": "18C", "is_error": False},
                        {"type": "tool_result", "tool_use_id": "toolu_02", "content": "boom", "is_error": True},
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "Siguiente turno"}]},
            ],
        )

    def test_extra_headers_reach_the_wire_without_losing_api_key(self) -> None:
        request = _request(
            extra_headers={"anthropic-prompt-cache-key": "prefix-hash-123", "Accept": "application/json"},
        )
        _response, post = self._generate(_message_payload(), request)
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["anthropic-prompt-cache-key"], "prefix-hash-123")
        self.assertEqual(headers["x-api-key"], _API_KEY)
        self.assertEqual(headers["anthropic-version"], "2023-06-01")

    def test_empty_extra_header_never_degrades_credentials(self) -> None:
        request = _request(extra_headers={"x-api-key": "", "anthropic-version": ""})
        _response, post = self._generate(_message_payload(), request)
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["x-api-key"], _API_KEY)
        self.assertEqual(headers["anthropic-version"], "2023-06-01")

    def test_malformed_tool_use_input_degrades_to_empty_arguments(self) -> None:
        for raw_block in (
            {"type": "tool_use", "id": "toolu_03", "name": "broken"},
            {"type": "tool_use", "id": "toolu_04", "name": "null-input", "input": None},
            {"type": "tool_use", "id": "toolu_05", "name": "list-input", "input": ["not", "a", "dict"]},
        ):
            with self.subTest(block=raw_block):
                wire = {
                    "id": "msg_tools",
                    "type": "message",
                    "content": [{"type": "text", "text": "ok"}, raw_block],
                    "stop_reason": "tool_use",
                }
                response, _post = self._generate(wire, _request(tools=_tools()))
                self.assertEqual(len(response.tool_calls), 1)
                self.assertEqual(response.tool_calls[0].arguments, "{}")
                self.assertEqual(response.tool_calls[0].parsed_arguments(), {})

    def test_stop_reason_normalization(self) -> None:
        for stop_reason, expected in (("end_turn", "end_turn"), (None, ""), ("max_tokens", "max_tokens")):
            with self.subTest(stop_reason=stop_reason):
                wire = _message_payload()
                if stop_reason is not None:
                    wire["stop_reason"] = stop_reason
                response, _post = self._generate(wire, _request())
                self.assertEqual(response.finish_reason, expected)
                self.assertEqual(response.tool_calls, ())


if __name__ == "__main__":
    unittest.main()
