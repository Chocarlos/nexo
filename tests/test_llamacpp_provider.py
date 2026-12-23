from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from nexo.llm_providers.base import ModelRequest
from nexo.llm_providers.llamacpp_provider import LlamaCppProvider
from nexo.ollama_client import ChatResult


class LlamaCppProviderTests(unittest.TestCase):
    @patch("nexo.llm_providers.llamacpp_provider.requests.get")
    def test_healthcheck_uses_local_endpoint_without_real_server(self, mock_get) -> None:
        response = MagicMock()
        response.status_code = 200
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        provider = LlamaCppProvider(
            alias="local_cpp",
            model="qwen.gguf",
            base_url="http://127.0.0.1:8080",
            timeout_seconds=2,
        )
        health = provider.healthcheck()

        self.assertTrue(health.available)
        self.assertEqual(health.provider, "llamacpp")
        self.assertEqual(health.alias, "local_cpp")
        self.assertEqual(health.endpoint, "http://127.0.0.1:8080")
        self.assertIn("json_mode", health.capabilities)
        mock_get.assert_called_once_with(
            "http://127.0.0.1:8080/health", timeout=2, allow_redirects=False, proxies={"no_proxy": "*"}
        )

    @patch("nexo.llm_providers.llamacpp_provider.requests.get")
    def test_healthcheck_rejects_redirect_instead_of_reporting_available(self, mock_get) -> None:
        mock_get.return_value.status_code = 302
        provider = LlamaCppProvider(alias="local_cpp", model="qwen.gguf")

        health = provider.healthcheck()

        self.assertFalse(health.available)
        self.assertIn("redireccion", health.error or "")
        self.assertEqual(mock_get.call_count, 3)
        for call in mock_get.call_args_list:
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["proxies"], {"no_proxy": "*"})

    @patch("nexo.llm_providers.llamacpp_provider.requests.get")
    def test_healthcheck_reports_unavailable_cleanly(self, mock_get) -> None:
        import requests

        mock_get.side_effect = requests.ConnectionError("refused")
        provider = LlamaCppProvider(
            alias="local_cpp",
            model="qwen.gguf",
            base_url="http://127.0.0.1:8080",
            timeout_seconds=2,
        )

        health = provider.healthcheck()

        self.assertFalse(health.available)
        self.assertIn("refused", health.error or "")

    def test_generate_forwards_json_mode_and_advanced_options(self) -> None:
        provider = LlamaCppProvider(
            alias="local_cpp",
            model="qwen.gguf",
            base_url="http://127.0.0.1:8080",
            timeout_seconds=2,
        )
        provider.client = MagicMock()
        provider.client.chat_detailed.return_value = ChatResult(content='{"ok": true}')

        response = provider.generate(
            ModelRequest(
                alias="local_cpp",
                model="qwen.gguf",
                messages=[{"role": "user", "content": "hola"}],
                max_output_tokens=128,
                json_mode=True,
                advanced={"temperature": 0.1, "top_p": 0.9},
            )
        )

        self.assertEqual(response.provider, "llamacpp")
        self.assertEqual(response.alias, "local_cpp")
        self.assertEqual(response.content, '{"ok": true}')
        kwargs = provider.client.chat_detailed.call_args.kwargs
        self.assertEqual(kwargs["model"], "qwen.gguf")
        self.assertEqual(kwargs["max_output_tokens"], 128)
        self.assertEqual(kwargs["extra_payload"]["temperature"], 0.1)
        self.assertEqual(kwargs["extra_payload"]["top_p"], 0.9)
        self.assertEqual(kwargs["extra_payload"]["response_format"], {"type": "json_object"})


if __name__ == "__main__":
    unittest.main()
