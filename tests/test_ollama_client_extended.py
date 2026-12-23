from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

import requests

from nexo.ollama_client import (
    ChatClientError,
    OllamaClient,
    OllamaClientError,
    OllamaThinkingUnsupportedError,
    OllamaToolsUnsupportedError,
    OpenAICompatibleClient,
)

WIRE_TOOLS = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]
NO_TOOLS_BODY = '{"error":"registry.ollama.ai/library/llama3:latest does not support tools"}'
NO_THINKING_BODY = '{"error":"\\"qwen2.5:7b\\" does not support thinking"}'


def _client(model: str = "llama3") -> OllamaClient:
    return OllamaClient(base_url="http://localhost:11434", model=model)


class TestOllamaClientConnectionErrors(unittest.TestCase):
    def test_connection_error_raises(self) -> None:
        client = _client()
        with patch("requests.post", side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("conectar", str(ctx.exception))

    def test_request_exception_raises(self) -> None:
        client = _client()
        with patch("requests.post", side_effect=requests.RequestException("generic")):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("peticion", str(ctx.exception))


class TestOllamaClientHttpErrors(unittest.TestCase):
    def _mock_response(self, status_code: int) -> MagicMock:
        resp = MagicMock()
        resp.status_code = status_code
        http_err = requests.HTTPError(response=resp)
        http_err.response = resp
        resp.raise_for_status.side_effect = http_err
        return resp

    def test_404_raises_model_not_installed(self) -> None:
        client = _client()
        resp = self._mock_response(404)
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("instalado", str(ctx.exception))

    def test_500_raises_server_error(self) -> None:
        client = _client()
        resp = self._mock_response(500)
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("500", str(ctx.exception))

    def test_other_http_error(self) -> None:
        client = _client()
        resp = self._mock_response(403)
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("403", str(ctx.exception))

    def test_400_does_not_support_tools_raises_typed_error(self) -> None:
        client = _client()
        resp = self._mock_response(400)
        resp.text = NO_TOOLS_BODY
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaToolsUnsupportedError) as ctx:
                client.chat_detailed([{"role": "user", "content": "hi"}], tools=WIRE_TOOLS)
        self.assertIn("llama3", str(ctx.exception))
        self.assertIsInstance(ctx.exception, OllamaClientError)

    def test_400_same_text_without_tools_in_request_stays_generic(self) -> None:
        client = _client()
        resp = self._mock_response(400)
        resp.text = NO_TOOLS_BODY
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
        self.assertNotIsInstance(ctx.exception, OllamaToolsUnsupportedError)
        self.assertIn("400", str(ctx.exception))

    def test_400_with_another_body_stays_generic(self) -> None:
        client = _client()
        resp = self._mock_response(400)
        resp.text = '{"error":"invalid option"}'
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat_detailed([{"role": "user", "content": "hi"}], tools=WIRE_TOOLS)
        self.assertNotIsInstance(ctx.exception, OllamaToolsUnsupportedError)
        self.assertIn("400", str(ctx.exception))

    def test_400_with_unreadable_body_stays_generic(self) -> None:
        client = _client()
        resp = self._mock_response(400)
        type(resp).text = PropertyMock(side_effect=OSError("cuerpo ilegible"))
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat_detailed([{"role": "user", "content": "hi"}], tools=WIRE_TOOLS)
        self.assertNotIsInstance(ctx.exception, OllamaToolsUnsupportedError)
        self.assertIn("400", str(ctx.exception))

    def test_400_does_not_support_thinking_raises_typed_error(self) -> None:
        client = _client("qwen2.5:7b")
        resp = self._mock_response(400)
        resp.text = NO_THINKING_BODY
        for think in ("low", "medium", True):
            with self.subTest(think=think), patch("requests.post", return_value=resp):
                with self.assertRaises(OllamaThinkingUnsupportedError) as ctx:
                    client.chat([{"role": "user", "content": "hi"}], extra_payload={"think": think})
                self.assertIn("qwen2.5:7b", str(ctx.exception))
                self.assertIsInstance(ctx.exception, OllamaClientError)

    def test_400_thinking_text_without_an_active_think_stays_generic(self) -> None:
        """`think: false` (o no pedir `think`) no puede ser el motivo del rechazo: sigue siendo un 400 cualquiera."""
        client = _client("qwen2.5:7b")
        resp = self._mock_response(400)
        resp.text = NO_THINKING_BODY
        for extra in ({"think": False}, {}, None):
            with self.subTest(extra=extra), patch("requests.post", return_value=resp):
                with self.assertRaises(OllamaClientError) as ctx:
                    client.chat([{"role": "user", "content": "hi"}], extra_payload=extra)
                self.assertNotIsInstance(ctx.exception, OllamaThinkingUnsupportedError)
                self.assertIn("400", str(ctx.exception))

    def test_400_with_another_body_and_think_stays_generic(self) -> None:
        client = _client("qwen2.5:7b")
        resp = self._mock_response(400)
        resp.text = '{"error":"invalid option"}'
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}], extra_payload={"think": "low"})
        self.assertNotIsInstance(ctx.exception, OllamaThinkingUnsupportedError)
        self.assertIn("400", str(ctx.exception))

    def test_tools_rejection_wins_when_the_body_names_tools(self) -> None:
        """Con `tools` y `think` a la vez, el error tipado es el que nombra el cuerpo."""
        client = _client("llama3")
        resp = self._mock_response(400)
        resp.text = NO_TOOLS_BODY
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaToolsUnsupportedError):
                client.chat_detailed(
                    [{"role": "user", "content": "hi"}], tools=WIRE_TOOLS, extra_payload={"think": "low"}
                )
        resp.text = NO_THINKING_BODY
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaThinkingUnsupportedError):
                client.chat_detailed(
                    [{"role": "user", "content": "hi"}], tools=WIRE_TOOLS, extra_payload={"think": "low"}
                )


class TestOllamaClientNoContent(unittest.TestCase):
    def test_empty_content_raises(self) -> None:
        client = _client()
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"message": {"content": ""}}
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}])
            self.assertIn("contenido", str(ctx.exception))


class TestOllamaStreaming(unittest.TestCase):
    def _make_resp(self, lines: list[str]) -> MagicMock:
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.iter_content.return_value = ((line + "\n").encode() for line in lines)
        return resp

    def test_invalid_ndjson_raises(self) -> None:
        client = _client()
        resp = self._make_resp(["not json {{{"])
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError) as ctx:
                client.chat([{"role": "user", "content": "hi"}], stream_callback=lambda x: None)
            self.assertIn("NDJSON", str(ctx.exception))

    def test_empty_stream_raises(self) -> None:
        client = _client()
        resp = self._make_resp([])
        with patch("requests.post", return_value=resp):
            with self.assertRaises(OllamaClientError):
                client.chat([{"role": "user", "content": "hi"}], stream_callback=lambda x: None)

    def test_stream_skips_empty_message(self) -> None:
        import json

        client = _client()
        lines = [
            json.dumps({"message": {"content": ""}}),
            json.dumps({"message": {"content": "hello"}}),
            json.dumps({"done": True}),
        ]
        resp = self._make_resp(lines)
        collected: list[str] = []
        with patch("requests.post", return_value=resp):
            result = client.chat([{"role": "user", "content": "hi"}], stream_callback=collected.append)
        self.assertEqual(result, "hello")
        self.assertEqual(collected, ["hello"])


class TestOllamaListModels(unittest.TestCase):
    def _make_tags_resp(self, models: list[dict]) -> MagicMock:
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"models": models}
        return resp

    def test_returns_model_names(self) -> None:
        client = _client()
        resp = self._make_tags_resp([{"name": "llama3"}, {"name": "mistral"}])
        with patch("requests.get", return_value=resp):
            names = client.list_models(force=True)
        self.assertIn("llama3", names)
        self.assertIn("mistral", names)

    def test_uses_cache(self) -> None:
        client = _client()
        client._models_cache = (1e18, ("cached_model",))  # Far future timestamp
        names = client.list_models()
        self.assertEqual(names, ("cached_model",))

    def test_timeout_raises(self) -> None:
        client = _client()
        with patch("requests.get", side_effect=requests.Timeout("timed out")):
            with self.assertRaises(OllamaClientError):
                client.list_models(force=True)

    def test_connection_error_raises(self) -> None:
        client = _client()
        with patch("requests.get", side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(OllamaClientError):
                client.list_models(force=True)

    def test_request_exception_raises(self) -> None:
        client = _client()
        with patch("requests.get", side_effect=requests.RequestException("generic")):
            with self.assertRaises(OllamaClientError):
                client.list_models(force=True)

    def test_invalid_json_raises(self) -> None:
        client = _client()
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.side_effect = ValueError("bad json")
        with patch("requests.get", return_value=resp):
            with self.assertRaises(OllamaClientError):
                client.list_models(force=True)

    def test_non_list_models_raises(self) -> None:
        client = _client()
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"models": "not_a_list"}
        with patch("requests.get", return_value=resp):
            with self.assertRaises(OllamaClientError):
                client.list_models(force=True)


class TestOllamaHasModel(unittest.TestCase):
    def test_empty_model_returns_false(self) -> None:
        client = _client()
        self.assertFalse(client.has_model(""))

    def test_exact_match(self) -> None:
        client = _client()
        client._models_cache = (1e18, ("llama3", "mistral"))
        self.assertTrue(client.has_model("llama3"))

    def test_latest_suffix_match(self) -> None:
        client = _client()
        client._models_cache = (1e18, ("llama3:latest",))
        self.assertTrue(client.has_model("llama3"))

    def test_no_match_returns_false(self) -> None:
        client = _client()
        client._models_cache = (1e18, ("mistral",))
        self.assertFalse(client.has_model("llama3"))


class TestOpenAICompatibleClient(unittest.TestCase):
    def _client(
        self, base_url: str = "http://api.example.com", api_key_env: str = "OPENAI_KEY"
    ) -> OpenAICompatibleClient:
        return OpenAICompatibleClient(base_url=base_url, api_key_env=api_key_env)

    def test_missing_base_url_raises(self) -> None:
        client = self._client(base_url="")
        with self.assertRaises(ChatClientError):
            client.chat([], "gpt-4")

    def test_missing_api_key_env_raises(self) -> None:
        client = self._client(api_key_env="")
        with self.assertRaises(ChatClientError):
            client.chat([], "gpt-4")

    def test_missing_env_var_raises(self) -> None:
        client = self._client(api_key_env="NONEXISTENT_KEY_XYZ_12345")
        os.environ.pop("NONEXISTENT_KEY_XYZ_12345", None)
        with self.assertRaises(ChatClientError) as ctx:
            client.chat([], "gpt-4")
        self.assertIn("NONEXISTENT_KEY_XYZ_12345", str(ctx.exception))

    def test_request_exception_raises(self) -> None:
        client = self._client()
        err_resp = MagicMock()
        err_resp.text = "Forbidden"
        exc = requests.RequestException("forbidden")
        exc.response = err_resp
        with patch.dict(os.environ, {"OPENAI_KEY": "sk-test"}):
            with patch("requests.post", side_effect=exc):
                with self.assertRaises(ChatClientError):
                    client.chat([{"role": "user", "content": "hi"}], "gpt-4")

    def test_request_exception_redacts_response_body(self) -> None:
        secret = "sk-test-redaction-1234567890abcdef"
        client = self._client()
        err_resp = MagicMock()
        err_resp.text = f"bad token {secret}"
        exc = requests.RequestException("forbidden")
        exc.response = err_resp
        with patch.dict(os.environ, {"OPENAI_KEY": secret}):
            with patch("requests.post", side_effect=exc):
                with self.assertRaises(ChatClientError) as ctx:
                    client.chat([{"role": "user", "content": "hi"}], "gpt-4")

        rendered = str(ctx.exception)
        self.assertNotIn(secret, rendered)
        self.assertIn("[REDACTED", rendered)

    def test_empty_response_raises(self) -> None:
        client = self._client()
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"choices": []}
        with patch.dict(os.environ, {"OPENAI_KEY": "sk-test"}):
            with patch("requests.post", return_value=resp):
                with self.assertRaises(ChatClientError):
                    client.chat([{"role": "user", "content": "hi"}], "gpt-4")

    def test_successful_response(self) -> None:
        client = self._client()
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"choices": [{"message": {"content": "Hello!"}}]}
        with patch.dict(os.environ, {"OPENAI_KEY": "sk-test"}):
            with patch("requests.post", return_value=resp):
                result = client.chat([{"role": "user", "content": "hi"}], "gpt-4")
        self.assertEqual(result, "Hello!")

    def test_endpoint_url_with_existing_path(self) -> None:
        client = self._client(base_url="http://api.example.com/chat/completions")
        self.assertEqual(client._endpoint_url(), "http://api.example.com/chat/completions")

    def test_endpoint_url_appended(self) -> None:
        client = self._client(base_url="http://api.example.com")
        self.assertIn("/chat/completions", client._endpoint_url())


class TestOpenAIExtractContent(unittest.TestCase):
    def test_no_choices_returns_empty(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": []})
        self.assertEqual(result, "")

    def test_non_list_choices_returns_empty(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": "not_a_list"})
        self.assertEqual(result, "")

    def test_non_dict_first_choice_returns_empty(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": ["not_a_dict"]})
        self.assertEqual(result, "")

    def test_non_dict_message_returns_empty(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": [{"message": "not_dict"}]})
        self.assertEqual(result, "")

    def test_string_content_returned(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": [{"message": {"content": "  Hello  "}}]})
        self.assertEqual(result, "Hello")

    def test_list_content_with_strings(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": [{"message": {"content": ["Part 1", "Part 2"]}}]})
        self.assertIn("Part 1", result)
        self.assertIn("Part 2", result)

    def test_list_content_with_dicts(self) -> None:
        result = OpenAICompatibleClient._extract_content(
            {"choices": [{"message": {"content": [{"text": "Hello from dict"}]}}]}
        )
        self.assertIn("Hello from dict", result)

    def test_list_content_non_dict_skipped(self) -> None:
        result = OpenAICompatibleClient._extract_content(
            {"choices": [{"message": {"content": [42, {"text": "valid"}]}}]}
        )
        self.assertEqual(result, "valid")

    def test_non_list_content_returns_empty(self) -> None:
        result = OpenAICompatibleClient._extract_content({"choices": [{"message": {"content": 42}}]})
        self.assertEqual(result, "")


if __name__ == "__main__":
    unittest.main()
