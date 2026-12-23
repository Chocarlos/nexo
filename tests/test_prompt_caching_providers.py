"""Ola D: cache_control de Anthropic, plegado de system tardio y keep_alive de Ollama."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from nexo.llm_providers.anthropic_cache import (
    fold_late_context,
    mark_history_breakpoint,
    system_payload,
    trailing_context_message,
)
from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import ModelMessage, ModelRequest, TextContent, ToolResultContent
from nexo.llm_providers.ollama_provider import DEFAULT_KEEP_ALIVE, OllamaProvider
from nexo.ollama_client import OllamaClient

_POST_TARGET = "nexo.llm_providers.anthropic_provider.requests.post"
_API_KEY = "sk-ant-cache-suite-1234567890"
_EPHEMERAL = {"type": "ephemeral"}

# Layout `tail`: system estatico + historial + contexto/guia dinamicos + user final.
_TAIL_MESSAGES = [
    ModelMessage(role="system", content="ESTATICO"),
    ModelMessage(role="user", content="pregunta 1"),
    ModelMessage(role="assistant", content="respuesta 1"),
    ModelMessage(role="system", content="Resumen acumulado de la sesion y del proyecto:\nR"),
    ModelMessage(role="system", content="Contexto tecnico activo:\nC"),
    ModelMessage(role="system", content="Guia del turno:\nG"),
    ModelMessage(role="user", content="pregunta 2"),
]


def _response() -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.headers = {}
    response.json.return_value = {
        "id": "msg_1",
        "type": "message",
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": 9, "output_tokens": 4, "cache_read_input_tokens": 120},
    }
    return response


class AnthropicTailLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, {"ANTHROPIC_API_KEY": _API_KEY})
        env.start()
        self.addCleanup(env.stop)
        self.provider = AnthropicProvider(alias="cloud_fallback", model="claude-test")

    def _payload(self, messages: list[ModelMessage], **kwargs) -> dict[str, object]:
        request = ModelRequest(
            alias="cloud_fallback", model="claude-test", messages=messages, max_output_tokens=64, **kwargs
        )
        with patch(_POST_TARGET, return_value=_response()) as post:
            self.provider.generate(request)
        return post.call_args.kwargs["json"]

    def test_late_system_messages_fold_into_the_final_user_message(self) -> None:
        payload = self._payload(_TAIL_MESSAGES)

        self.assertEqual(payload["system"], "ESTATICO")
        messages = payload["messages"]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user"])
        final = messages[-1]["content"]
        self.assertTrue(final.startswith("Resumen acumulado"))
        self.assertIn("Contexto tecnico activo:\nC", final)
        self.assertIn("Guia del turno:\nG", final)
        self.assertTrue(final.endswith("pregunta 2"))
        # El historial no se toca: es el prefijo cacheable.
        self.assertEqual(messages[0]["content"], "pregunta 1")
        self.assertEqual(messages[1]["content"], "respuesta 1")

    def test_prefix_before_the_final_message_is_identical_between_turns(self) -> None:
        turn1 = self._payload(_TAIL_MESSAGES)
        turn2_messages = [
            *_TAIL_MESSAGES[:3],
            ModelMessage(role="user", content="pregunta 2"),
            ModelMessage(role="assistant", content="respuesta 2"),
            ModelMessage(role="system", content="Contexto tecnico activo:\nOTRO CONTEXTO"),
            ModelMessage(role="system", content="Guia del turno:\nOTRA GUIA"),
            ModelMessage(role="user", content="pregunta 3"),
        ]
        turn2 = self._payload(turn2_messages)

        self.assertEqual(turn1["system"], turn2["system"])
        self.assertEqual(turn1["messages"][:2], turn2["messages"][:2])

    def test_without_prompt_caching_there_is_no_cache_control(self) -> None:
        payload = self._payload(_TAIL_MESSAGES)

        self.assertNotIn("cache_control", repr(payload))
        self.assertIsInstance(payload["system"], str)

    def test_prompt_caching_marks_system_and_history_breakpoints(self) -> None:
        payload = self._payload(_TAIL_MESSAGES, prompt_caching=True)

        self.assertEqual(payload["system"], [{"type": "text", "text": "ESTATICO", "cache_control": _EPHEMERAL}])
        messages = payload["messages"]
        # Fin del historial = mensaje previo al user final.
        self.assertEqual(messages[1]["content"], [{"type": "text", "text": "respuesta 1", "cache_control": _EPHEMERAL}])
        # El user final (dinamico) NO lleva punto de corte.
        self.assertIsInstance(messages[-1]["content"], str)
        self.assertEqual(repr(payload).count("cache_control"), 2)

    def test_prompt_caching_first_turn_only_marks_the_system(self) -> None:
        payload = self._payload(
            [ModelMessage(role="system", content="ESTATICO"), ModelMessage(role="user", content="hola")],
            prompt_caching=True,
        )

        self.assertEqual(repr(payload).count("cache_control"), 1)

    def test_head_layout_behaves_as_before(self) -> None:
        payload = self._payload(
            [
                ModelMessage(role="system", content="A"),
                ModelMessage(role="system", content="B"),
                ModelMessage(role="user", content="hola"),
            ]
        )

        self.assertEqual(payload["system"], "A\n\nB")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "hola"}])

    def test_late_context_before_tool_result_goes_after_the_tool_results(self) -> None:
        messages = [
            ModelMessage(role="system", content="ESTATICO"),
            ModelMessage(role="user", content="usa la herramienta"),
            ModelMessage(
                role="tool",
                content=(ToolResultContent(tool_call_id="t1", content="resultado", is_error=False),),
            ),
        ]
        messages.insert(2, ModelMessage(role="system", content="Guia del turno:\nG"))

        payload = self._payload(messages)

        final = payload["messages"][-1]["content"]
        self.assertEqual(final[0]["type"], "tool_result")  # la API exige tool_result primero
        self.assertEqual(final[-1], {"type": "text", "text": "Guia del turno:\nG"})

    def test_trailing_context_without_user_becomes_a_user_message(self) -> None:
        payload = self._payload(
            [
                ModelMessage(role="user", content="hola"),
                ModelMessage(role="assistant", content="buenas"),
                ModelMessage(role="system", content="Guia del turno:\nG"),
            ]
        )

        self.assertEqual(payload["messages"][-1]["role"], "user")
        self.assertIn("Guia del turno", repr(payload["messages"][-1]))

    def test_structured_text_system_part_is_supported(self) -> None:
        payload = self._payload(
            [
                ModelMessage(role="system", content=(TextContent("ESTATICO"),)),
                ModelMessage(role="user", content="hola"),
            ]
        )

        self.assertEqual(payload["system"], "ESTATICO")


class AnthropicCacheHelperTests(unittest.TestCase):
    def test_fold_keeps_string_content_a_string(self) -> None:
        ctx = ["uno", "", "dos"]
        self.assertEqual(fold_late_context("pregunta", ctx), "uno\n\ndos\n\npregunta")
        self.assertEqual(ctx, [])  # consumido

    def test_fold_without_context_is_identity(self) -> None:
        self.assertEqual(fold_late_context("x", []), "x")
        blocks = [{"type": "text", "text": "x"}]
        self.assertIs(fold_late_context(blocks, []), blocks)

    def test_fold_prepends_block_to_structured_user_content(self) -> None:
        out = fold_late_context([{"type": "text", "text": "x"}], ["ctx"])
        self.assertEqual(out[0], {"type": "text", "text": "ctx"})

    def test_trailing_context_message(self) -> None:
        self.assertIsNone(trailing_context_message([]))
        self.assertIsNone(trailing_context_message([""]))

    def test_system_payload(self) -> None:
        self.assertIsNone(system_payload([], prompt_caching=True))
        self.assertEqual(system_payload(["a", "b"], prompt_caching=False), "a\n\nb")
        self.assertEqual(
            system_payload(["a"], prompt_caching=True), [{"type": "text", "text": "a", "cache_control": _EPHEMERAL}]
        )

    def test_history_breakpoint_edge_cases(self) -> None:
        self.assertFalse(mark_history_breakpoint([{"role": "user", "content": "solo"}]))
        self.assertFalse(
            mark_history_breakpoint([{"role": "assistant", "content": ""}, {"role": "user", "content": "x"}])
        )
        messages = [
            {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
            {"role": "user", "content": "x"},
        ]
        self.assertTrue(mark_history_breakpoint(messages))
        self.assertNotIn("cache_control", messages[0]["content"][0])
        self.assertEqual(messages[0]["content"][-1]["cache_control"], _EPHEMERAL)


class OllamaKeepAliveTests(unittest.TestCase):
    def _kwargs(self, **request_kwargs) -> dict[str, object]:
        client = MagicMock(spec=OllamaClient)
        client.chat.return_value = "respuesta"
        provider = OllamaProvider(alias="local_default", model="llama3", client=client)
        provider.generate(
            ModelRequest(
                alias="local_default",
                model="llama3",
                messages=[{"role": "user", "content": "hola"}],
                max_output_tokens=64,
                **request_kwargs,
            )
        )
        return client.chat.call_args.kwargs

    def test_default_keep_alive_is_applied(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NEXO_OLLAMA_KEEP_ALIVE", None)
            kwargs = self._kwargs()

        self.assertEqual(kwargs["extra_payload"]["keep_alive"], DEFAULT_KEEP_ALIVE)

    def test_profile_keep_alive_wins(self) -> None:
        kwargs = self._kwargs(advanced={"keep_alive": "2h"})

        self.assertEqual(kwargs["extra_payload"]["keep_alive"], "2h")

    def test_env_overrides_default_and_can_disable_it(self) -> None:
        with patch.dict(os.environ, {"NEXO_OLLAMA_KEEP_ALIVE": "45m"}):
            self.assertEqual(self._kwargs()["extra_payload"]["keep_alive"], "45m")
        with patch.dict(os.environ, {"NEXO_OLLAMA_KEEP_ALIVE": "default"}):
            self.assertNotIn("keep_alive", self._kwargs().get("extra_payload") or {})
        with patch.dict(os.environ, {"NEXO_OLLAMA_KEEP_ALIVE": ""}):
            self.assertNotIn("keep_alive", self._kwargs().get("extra_payload") or {})


if __name__ == "__main__":
    unittest.main()
