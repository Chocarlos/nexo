"""Ola C1 (T-INTEGRACION-ARNES): tools nativas en el contrato de providers.

Cubre openai_compatible (wire OpenAI) y ollama (wire nativo): envio de tools,
parseo de tool_calls/finish_reason, presupuesto de acotado y respuestas
malformadas (input NO confiable).
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from nexo.llm_providers.base import ModelRequest, ProviderError, ToolDefinition
from nexo.llm_providers.ollama_provider import OllamaProvider
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.ollama_client import (
    ChatResult,
    OllamaClient,
    OllamaClientError,
    OllamaThinkingUnsupportedError,
    OllamaToolsUnsupportedError,
    OpenAICompatibleClient,
    WireToolCall,
    _parse_ollama_tool_calls,
)

TOOLS = (
    ToolDefinition(
        name="read_file",
        description="Lee un archivo",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    ),
)


def _openai_tool_response(*, arguments_dict: bool = False, with_content: bool = True) -> MagicMock:
    response = MagicMock()
    response.raise_for_status.return_value = None
    arguments: object = {"path": "nexo/core.py"} if arguments_dict else json.dumps({"path": "nexo/core.py"})
    message: dict[str, object] = {
        "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": arguments}}]
    }
    if with_content:
        message["content"] = "Voy a leer el archivo."
    response.json.return_value = {
        "choices": [{"message": message, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
    }
    return response


class OpenAICompatibleToolsTests(unittest.TestCase):
    def _provider(self) -> OpenAICompatibleProvider:
        return OpenAICompatibleProvider(
            alias="cloud_fallback",
            model="gpt-test",
            base_url="https://api.example.test/v1",
            api_key_env="NEXO_TEST_OPENAI_KEY",
        )

    def test_wire_tools_sent_with_tool_choice(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(content="ok")

        provider.generate(
            ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m", tools=TOOLS)
        )

        kwargs = provider.client.chat_detailed.call_args.kwargs
        self.assertEqual(kwargs["tools"][0]["type"], "function")
        self.assertEqual(kwargs["tools"][0]["function"]["name"], "read_file")
        self.assertEqual(kwargs["tool_choice"], "auto")

    def test_no_tools_sent_when_request_empty(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(content="ok")

        provider.generate(ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m"))

        self.assertIsNone(provider.client.chat_detailed.call_args.kwargs["tools"])

    def test_tool_calls_parsed_to_contract(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(
            content="Voy a leer el archivo.",
            prompt_tokens=30,
            output_tokens=5,
            finish_reason="tool_calls",
            tool_calls=(WireToolCall(id="call_1", name="read_file", arguments='{"path": "nexo/core.py"}'),),
        )

        response = provider.generate(
            ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m", tools=TOOLS)
        )

        self.assertEqual(len(response.tool_calls), 1)
        call = response.tool_calls[0]
        self.assertEqual(call.id, "call_1")
        self.assertEqual(call.name, "read_file")
        self.assertEqual(call.parsed_arguments(), {"path": "nexo/core.py"})
        self.assertEqual(response.finish_reason, "tool_calls")
        self.assertEqual(response.prompt_tokens, 30)

    def test_wire_tool_calls_extraction_string_and_dict_arguments(self) -> None:
        for arguments_dict in (False, True):
            with self.subTest(arguments_dict=arguments_dict):
                payload = _openai_tool_response(arguments_dict=arguments_dict).json.return_value
                calls = OpenAICompatibleClient._extract_tool_calls(payload)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].name, "read_file")
                self.assertEqual(json.loads(calls[0].arguments), {"path": "nexo/core.py"})

    def test_wire_tool_calls_malformed_entries_discarded(self) -> None:
        payload: dict[str, object] = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            "no-dict",
                            {"id": "x", "function": "no-dict"},
                            {"id": "y", "function": {"name": ""}},  # sin nombre
                            {"id": "z", "function": {"name": "ok", "arguments": 42}},
                        ]
                    }
                }
            ]
        }
        calls = OpenAICompatibleClient._extract_tool_calls(payload)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "ok")
        self.assertEqual(calls[0].arguments, "")

    def test_tool_only_response_is_valid_not_error(self) -> None:
        client = OpenAICompatibleClient(
            base_url="https://api.example.test/v1", api_key_env="NEXO_TEST_OPENAI_KEY", timeout_seconds=5
        )
        response = _openai_tool_response(with_content=False)
        tools_wire = OpenAICompatibleProvider._wire_tools(
            ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m", tools=TOOLS)
        )
        with patch.dict("os.environ", {"NEXO_TEST_OPENAI_KEY": "sk-test"}, clear=False):
            with patch("nexo.ollama_client.requests.post", return_value=response):
                result = client.chat_detailed(
                    [{"role": "user", "content": "hola"}], model="m", tools=tools_wire or None
                )
        self.assertEqual(result.content, "")
        self.assertEqual(result.tool_calls[0].name, "read_file")
        self.assertEqual(result.finish_reason, "tool_calls")

    def test_supports_tools_and_capabilities(self) -> None:
        provider = self._provider()
        self.assertTrue(provider.supports_tools())
        self.assertIn("tools", provider.capabilities())


class OllamaToolsTests(unittest.TestCase):
    def _provider(self) -> OllamaProvider:
        return OllamaProvider(
            alias="local_default",
            model="llama3",
            client=OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5),
        )

    def test_wire_tools_ollama_shape(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(content="ok")

        provider.generate(
            ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m", tools=TOOLS)
        )

        kwargs = provider.client.chat_detailed.call_args.kwargs
        tool = kwargs["tools"][0]
        # /api/chat de Ollama exige el wrapper function; las definiciones planas no se reconocen.
        self.assertEqual(tool["type"], "function")
        self.assertEqual(tool["function"]["name"], "read_file")
        self.assertIn("parameters", tool["function"])
        self.assertNotIn("name", tool)

    def test_streaming_with_tools_preserves_callback(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(content="ok")

        def callback(_chunk):
            pass

        response = provider.generate(
            ModelRequest(
                alias="a",
                messages=[{"role": "user", "content": "hola"}],
                model="m",
                tools=TOOLS,
                stream_callback=callback,
            )
        )
        self.assertEqual(response.content, "ok")
        self.assertIs(provider.client.chat_detailed.call_args.kwargs["stream_callback"], callback)

    def test_ollama_tool_calls_dict_arguments_normalized(self) -> None:
        raw = [{"function": {"name": "read_file", "arguments": {"path": "nexo/core.py"}}}]
        calls = _parse_ollama_tool_calls(raw)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "read_file")
        self.assertEqual(json.loads(calls[0].arguments), {"path": "nexo/core.py"})

    def test_ollama_tool_calls_malformed_discarded(self) -> None:
        self.assertEqual(_parse_ollama_tool_calls("no-list"), ())
        self.assertEqual(_parse_ollama_tool_calls([42, {"function": None}]), ())
        self.assertEqual(len(_parse_ollama_tool_calls([{"function": {"name": "x", "arguments": "no-dict"}}])), 1)

    def test_chat_detailed_uses_native_usage(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(
            content="",
            prompt_tokens=11,
            output_tokens=4,
            finish_reason="stop",
            tool_calls=(WireToolCall(id="a", name="read_file", arguments="{}"),),
        )

        response = provider.generate(
            ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m", tools=TOOLS)
        )

        self.assertEqual(response.prompt_tokens, 11)
        self.assertEqual(response.tool_calls[0].name, "read_file")
        self.assertEqual(response.finish_reason, "stop")

    def test_without_tools_unchanged_path(self) -> None:
        provider = self._provider()
        provider.client = MagicMock()
        provider.client.chat.return_value = "respuesta"

        response = provider.generate(ModelRequest(alias="a", messages=[{"role": "user", "content": "hola"}], model="m"))

        provider.client.chat.assert_called_once()
        self.assertEqual(response.content, "respuesta")
        self.assertEqual(response.tool_calls, ())

    def test_supports_tools_and_capabilities(self) -> None:
        provider = self._provider()
        self.assertTrue(provider.supports_tools())
        self.assertIn("tools", provider.capabilities())


class OllamaModelWithoutToolsTests(unittest.TestCase):
    """Un modelo de Ollama sin herramientas nativas (HTTP 400) sigue respondiendo como chat de texto."""

    def _provider(self) -> OllamaProvider:
        provider = OllamaProvider(
            alias="local_fast",
            model="llama3",
            client=OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5),
        )
        provider.client = MagicMock()
        return provider

    @staticmethod
    def _request(**extra: object) -> ModelRequest:
        return ModelRequest(
            alias="local_fast", messages=[{"role": "user", "content": "hola"}], model="llama3", tools=TOOLS, **extra
        )

    def test_rejected_tools_degrade_to_a_text_chat(self) -> None:
        provider = self._provider()
        provider.client.chat_detailed.side_effect = OllamaToolsUnsupportedError("sin tools")
        provider.client.chat.return_value = '{"content":"respuesta de texto","tool_calls":[]}'

        response = provider.generate(self._request())

        self.assertEqual(response.content, "respuesta de texto")
        self.assertEqual(response.tool_calls, ())
        provider.client.chat_detailed.assert_called_once()
        self.assertIn("tools", provider.client.chat_detailed.call_args.kwargs)
        provider.client.chat.assert_called_once()
        self.assertEqual(provider.client.chat.call_args.kwargs["model"], "llama3")

    def test_the_rejection_is_remembered_for_the_model(self) -> None:
        provider = self._provider()
        provider.client.chat_detailed.side_effect = OllamaToolsUnsupportedError("sin tools")
        provider.client.chat.return_value = '{"content":"respuesta","tool_calls":[]}'
        self.assertTrue(provider.supports_tools())

        provider.generate(self._request())
        provider.generate(self._request())

        # Solo el primer intento viaja con tools; el segundo ya va como texto.
        self.assertEqual(provider.client.chat_detailed.call_count, 1)
        self.assertEqual(provider.client.chat.call_count, 2)
        self.assertFalse(provider.supports_tools())
        self.assertNotIn("tools", provider.capabilities())
        self.assertIn("streaming", provider.capabilities())

    def test_text_fallback_keeps_protocol_off_the_stream(self) -> None:
        provider = self._provider()
        provider.client.chat_detailed.side_effect = OllamaToolsUnsupportedError("sin tools")
        provider.client.chat.return_value = '{"content":"ok","tool_calls":[]}'

        def callback(_chunk: str) -> None:
            pass

        response = provider.generate(self._request(stream_callback=callback))

        self.assertEqual(response.content, "ok")
        retry = provider.client.chat.call_args.kwargs
        self.assertNotIn("stream_callback", retry)
        self.assertIsInstance(retry["extra_payload"]["format"], dict)
        self.assertNotIn("tools", retry)

    def test_other_client_errors_do_not_mark_the_model(self) -> None:
        provider = self._provider()
        provider.client.chat_detailed.side_effect = OllamaClientError("timeout")

        with self.assertRaises(ProviderError):
            provider.generate(self._request())

        provider.client.chat.assert_not_called()
        self.assertTrue(provider.supports_tools())

    def test_failure_of_the_text_retry_is_a_provider_error(self) -> None:
        provider = self._provider()
        provider.client.chat_detailed.side_effect = OllamaToolsUnsupportedError("sin tools")
        provider.client.chat.side_effect = OllamaClientError("sin conexion")

        with self.assertRaises(ProviderError):
            provider.generate(self._request())


class OllamaModelWithoutThinkingTests(unittest.TestCase):
    """Un modelo de Ollama sin razonamiento (HTTP 400 «does not support thinking») sigue respondiendo sin `think`."""

    def _provider(self) -> OllamaProvider:
        provider = OllamaProvider(
            alias="local_fast",
            model="qwen2.5:7b",
            client=OllamaClient(base_url="http://localhost:11434", model="qwen2.5:7b", timeout_seconds=5),
        )
        provider.client = MagicMock()
        return provider

    @staticmethod
    def _request(effort: str = "medium", **extra: object) -> ModelRequest:
        return ModelRequest(
            alias="local_fast",
            messages=[{"role": "user", "content": "hola"}],
            model="qwen2.5:7b",
            reasoning_effort=effort,
            **extra,
        )

    @staticmethod
    def _sent_think(call: object) -> object:
        return call.kwargs["extra_payload"].get("think", "<ausente>")  # type: ignore[attr-defined]

    def test_effort_travels_as_think_before_the_model_is_known(self) -> None:
        provider = self._provider()
        provider.client.chat.return_value = "respuesta"

        provider.generate(self._request("high"))

        self.assertEqual(self._sent_think(provider.client.chat.call_args), "high")

    def test_rejected_think_is_retried_without_it(self) -> None:
        provider = self._provider()
        provider.client.chat.side_effect = [OllamaThinkingUnsupportedError("sin think"), "respuesta"]

        response = provider.generate(self._request("medium"))

        self.assertEqual(response.content, "respuesta")
        first, second = provider.client.chat.call_args_list
        self.assertEqual(self._sent_think(first), "medium")
        self.assertEqual(self._sent_think(second), "<ausente>")
        # El reintento conserva el resto de la peticion (keep_alive del perfil por defecto incluido).
        self.assertEqual(
            {key: value for key, value in first.kwargs["extra_payload"].items() if key != "think"},
            second.kwargs["extra_payload"],
        )

    def test_the_rejection_is_remembered_for_the_model(self) -> None:
        provider = self._provider()
        provider.client.chat.side_effect = [OllamaThinkingUnsupportedError("sin think"), "uno", "dos"]

        provider.generate(self._request("medium"))
        provider.generate(self._request("high"))

        # El segundo turno ya viaja sin `think`: solo hubo un rechazo en toda la sesion.
        self.assertEqual(provider.client.chat.call_count, 3)
        self.assertEqual(self._sent_think(provider.client.chat.call_args_list[2]), "<ausente>")

    def test_effort_none_keeps_think_false_which_every_model_accepts(self) -> None:
        provider = self._provider()
        provider.client.chat.return_value = "respuesta"

        provider.generate(self._request("none"))

        self.assertIs(self._sent_think(provider.client.chat.call_args), False)

    def test_a_remembered_model_keeps_think_false(self) -> None:
        provider = self._provider()
        provider.client.chat.side_effect = [OllamaThinkingUnsupportedError("sin think"), "uno", "dos"]
        provider.generate(self._request("medium"))

        provider.generate(self._request("none"))

        self.assertIs(self._sent_think(provider.client.chat.call_args_list[2]), False)

    def test_retry_keeps_tools_and_the_stream_callback(self) -> None:
        provider = self._provider()
        provider.client.chat_detailed.side_effect = [
            OllamaThinkingUnsupportedError("sin think"),
            ChatResult(content="ok"),
        ]

        def callback(_chunk: str) -> None:
            pass

        response = provider.generate(self._request("low", tools=TOOLS, stream_callback=callback))

        self.assertEqual(response.content, "ok")
        first, second = provider.client.chat_detailed.call_args_list
        self.assertEqual(self._sent_think(first), "low")
        self.assertEqual(self._sent_think(second), "<ausente>")
        self.assertEqual(second.kwargs["tools"], first.kwargs["tools"])
        self.assertIs(second.kwargs["stream_callback"], callback)
        self.assertTrue(provider.supports_tools())

    def test_tools_and_think_rejected_in_sequence(self) -> None:
        """Modelo sin tools ni razonamiento: el rechazo de tools va a transporte de
        texto y el de think se degrada dentro del reintento del transporte."""
        provider = self._provider()
        provider.client.chat_detailed.side_effect = OllamaToolsUnsupportedError("sin tools")
        provider.client.chat.side_effect = [
            OllamaThinkingUnsupportedError("sin think"),
            '{"content": "respuesta de texto", "tool_calls": []}',
        ]

        response = provider.generate(self._request("medium", tools=TOOLS))

        self.assertEqual(response.content, "respuesta de texto")
        provider.client.chat_detailed.assert_called_once()
        self.assertEqual(provider.client.chat.call_count, 2)
        self.assertEqual(self._sent_think(provider.client.chat.call_args_list[1]), "<ausente>")
        self.assertFalse(provider.supports_tools())

    def test_a_thinking_rejection_without_an_active_think_is_a_provider_error(self) -> None:
        provider = self._provider()
        provider.client.chat.side_effect = OllamaThinkingUnsupportedError("inesperado")

        with self.assertRaises(ProviderError):
            provider.generate(self._request("none"))

        provider.client.chat.assert_called_once()

    def test_other_client_errors_do_not_mark_the_model(self) -> None:
        provider = self._provider()
        provider.client.chat.side_effect = [OllamaClientError("timeout"), "respuesta"]

        with self.assertRaises(ProviderError):
            provider.generate(self._request("medium"))
        provider.generate(self._request("medium"))

        self.assertEqual(self._sent_think(provider.client.chat.call_args_list[1]), "medium")

    def test_a_profile_think_override_is_dropped_too_once_rejected(self) -> None:
        provider = self._provider()
        provider.client.chat.side_effect = [OllamaThinkingUnsupportedError("sin think"), "respuesta"]

        provider.generate(self._request("", extra_payload={"think": True}))

        self.assertIs(self._sent_think(provider.client.chat.call_args_list[0]), True)
        self.assertEqual(self._sent_think(provider.client.chat.call_args_list[1]), "<ausente>")


class ToolResultRenderingTests(unittest.TestCase):
    def test_tool_role_renders_as_text_for_text_only_providers(self) -> None:
        from nexo.llm_providers.base import ModelMessage, ToolResultContent, legacy_text_messages

        messages = [
            ModelMessage(role="user", content="busca"),
            ModelMessage(role="assistant", content="llamo read_file"),
            ModelMessage(role="tool", content=(ToolResultContent(tool_call_id="call_1", content="contenido leido"),)),
        ]
        rendered = legacy_text_messages(messages)
        self.assertEqual(rendered[2]["role"], "tool")
        self.assertIn("[tool call_1] contenido leido", rendered[2]["content"])

    def test_tool_result_error_prefix(self) -> None:
        from nexo.llm_providers.base import ModelMessage, ToolResultContent, legacy_text_messages

        rendered = legacy_text_messages(
            [ModelMessage(role="tool", content=(ToolResultContent(tool_call_id="x", content="fallo", is_error=True),))]
        )
        self.assertIn("[ERROR] fallo", rendered[0]["content"])


if __name__ == "__main__":
    unittest.main()
