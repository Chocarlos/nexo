from __future__ import annotations

import json
import threading
import unittest
from unittest.mock import MagicMock, patch

import requests

from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.llm_providers.base import ModelRequest
from nexo.llm_providers.ollama_provider import OllamaProvider
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.ollama_client import OllamaClient, OllamaClientError, OpenAICompatibleClient


class OllamaClientTests(unittest.TestCase):
    def test_loopback_providers_bypass_environment_proxies(self) -> None:
        proxy = "http://127.0.0.1:9"
        requests_seen: list[tuple[str, str | None]] = []
        payloads = {
            "/api/chat": {"message": {"content": "ollama"}, "done": True},
            "/api/tags": {"models": [{"name": "fixture"}]},
            "/api/show": {"capabilities": ["completion"]},
            "/v1/chat/completions": {"choices": [{"message": {"content": "compatible"}}]},
            "/v1/models": {"data": [{"id": "fixture"}]},
        }

        def respond(request, **kwargs):
            requests_seen.append((request.path_url, requests.utils.select_proxy(request.url, kwargs["proxies"])))
            response = requests.Response()
            response.status_code = 200
            response.url = request.url
            response._content = json.dumps(payloads[request.path_url]).encode("utf-8")
            response._content_consumed = True
            return response

        with (
            patch.dict("os.environ", {"HTTP_PROXY": proxy, "ALL_PROXY": proxy, "NO_PROXY": ""}, clear=True),
            patch("requests.adapters.HTTPAdapter.send", side_effect=respond),
        ):
            messages = [{"role": "user", "content": "fixture"}]
            local = OllamaClient("http://127.0.0.1:11434", "fixture")
            compatible = OpenAICompatibleProvider(
                alias="local", model="fixture", base_url="http://[::1]:8000/v1", require_api_key=False
            )
            self.assertEqual(local.chat(messages), "ollama")
            self.assertEqual(local.list_models(), ("fixture",))
            local.show_model("fixture")
            self.assertEqual(compatible.client.chat(messages, "fixture"), "compatible")
            compatible.list_models()
            remote = OpenAICompatibleClient("http://example.invalid/v1", require_api_key=False)
            self.assertEqual(remote.chat(messages, "fixture"), "compatible")

        self.assertCountEqual(requests_seen[:-1], [(path, None) for path in payloads])
        self.assertEqual(requests_seen[-1], ("/v1/chat/completions", proxy))

    def test_cancelled_scope_stops_before_network_request(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        cancel_event = threading.Event()
        cancel_event.set()

        with patch("nexo.ollama_client.requests.post") as mocked_post:
            with self.assertRaises(OperationCancelled):
                with cancellation_scope(cancel_event):
                    client.chat([{"role": "user", "content": "hola"}])

        mocked_post.assert_not_called()

    def test_cancelled_scope_interrupts_stream_between_chunks(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        cancel_event = threading.Event()
        response = MagicMock()
        response.raise_for_status.return_value = None

        def lines():
            yield '{"message":{"content":"hola"},"done":false}'
            cancel_event.set()
            yield '{"message":{"content":" tarde"},"done":false}'

        response.iter_content.return_value = ((line + "\n").encode() for line in lines())
        with patch("nexo.ollama_client.requests.post", return_value=response):
            with self.assertRaises(OperationCancelled):
                with cancellation_scope(cancel_event):
                    client.chat([{"role": "user", "content": "hola"}], stream_callback=lambda _chunk: None)

        response.close.assert_called_once()

    def test_streaming_chat_aggregates_ndjson_chunks(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.iter_content.return_value = [
            b'{"message":{"content":"hola "},"done":false}\n',
            b'{"message":{"content":"mundo"},"done":false}\n',
            b'{"done":true}\n',
        ]
        streamed: list[str] = []

        with patch("nexo.ollama_client.requests.post", return_value=response):
            result = client.chat(
                [{"role": "user", "content": "hola"}],
                stream_callback=streamed.append,
            )

        self.assertEqual(result, "hola mundo")
        self.assertEqual(streamed, ["hola ", "mundo"])
        response.close.assert_called_once()

    def test_response_json_invalid(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.text = "<html>502 Bad Gateway</html>"
        response.json.side_effect = ValueError("not json")

        with patch("nexo.ollama_client.requests.post", return_value=response):
            with self.assertRaises(OllamaClientError) as raised:
                client.chat([{"role": "user", "content": "hola"}])

        self.assertIn("JSON invalido", str(raised.exception))

    def test_timeout_raises_chat_client_error(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)

        with patch("nexo.ollama_client.requests.post", side_effect=requests.Timeout("slow")):
            with self.assertRaises(OllamaClientError) as raised:
                client.chat([{"role": "user", "content": "hola"}])

        self.assertIn("tiempo de espera", str(raised.exception).lower())

    def test_5xx_response_raises(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        response = MagicMock()
        response.status_code = 500
        response.text = "internal error"
        http_error = requests.HTTPError("500 server error")
        http_error.response = response
        response.raise_for_status.side_effect = http_error

        with patch("nexo.ollama_client.requests.post", return_value=response):
            with self.assertRaises(OllamaClientError) as raised:
                client.chat([{"role": "user", "content": "hola"}])

        self.assertIn("error 500", str(raised.exception).lower())

    def test_chat_sends_output_budget_and_advanced_options(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"message": {"content": "ok"}}

        with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
            content = client.chat(
                [{"role": "user", "content": "hola"}],
                max_output_tokens=128,
                options={"temperature": 0.1},
                extra_payload={"keep_alive": "5m", "model": "ignored"},
                json_mode=True,
            )

        self.assertEqual(content, "ok")
        payload = mocked_post.call_args.kwargs["json"]
        self.assertEqual(payload["options"]["num_predict"], 128)
        self.assertEqual(payload["options"]["temperature"], 0.1)
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["keep_alive"], "5m")
        self.assertEqual(payload["model"], "llama3")

    def test_show_model_reports_vision_and_uses_cache(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llava", timeout_seconds=5)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "capabilities": ["completion", "vision"],
            "details": {
                "family": "clip",
                "parameter_size": "7B",
                "quantization_level": "Q4_K_M",
            },
        }
        with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
            first = client.show_model("llava")
            second = client.show_model("llava")

        self.assertEqual(first, second)
        self.assertIn("vision", first.capabilities)
        self.assertEqual(first.family, "clip")
        mocked_post.assert_called_once()
        self.assertEqual(mocked_post.call_args.kwargs["json"], {"model": "llava", "verbose": False})
        self.assertFalse(mocked_post.call_args.kwargs["allow_redirects"])

    def test_show_model_cache_can_be_invalidated(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llava", timeout_seconds=5)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"capabilities": ["vision"]}
        with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
            client.show_model("llava")
            client.invalidate_model_cache("llava")
            client.show_model("llava")

        self.assertEqual(mocked_post.call_count, 2)

    def test_invalidation_during_tags_request_cannot_republish_stale_cache(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="old", timeout_seconds=5)
        started = threading.Event()
        release = threading.Event()
        old_response = MagicMock()
        old_response.raise_for_status.return_value = None
        old_response.json.return_value = {"models": [{"name": "old:latest"}]}
        new_response = MagicMock()
        new_response.raise_for_status.return_value = None
        new_response.json.return_value = {"models": [{"name": "new:latest"}]}

        def get_models(*_args, **_kwargs):
            if not started.is_set():
                started.set()
                release.wait(timeout=2)
                return old_response
            return new_response

        result: list[tuple[str, ...]] = []
        with patch("nexo.ollama_client.requests.get", side_effect=get_models) as mocked_get:
            thread = threading.Thread(target=lambda: result.append(client.list_models()))
            thread.start()
            self.assertTrue(started.wait(timeout=2))
            client.invalidate_model_cache()
            release.set()
            thread.join(timeout=2)
            self.assertEqual(client.list_models(), ("new:latest",))

        self.assertEqual(result, [("old:latest",)])
        self.assertEqual(mocked_get.call_count, 2)

    def test_invalidation_during_show_request_cannot_republish_stale_cache(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="vision", timeout_seconds=5)
        started = threading.Event()
        release = threading.Event()
        old_response = MagicMock()
        old_response.raise_for_status.return_value = None
        old_response.json.return_value = {"capabilities": ["completion"]}
        new_response = MagicMock()
        new_response.raise_for_status.return_value = None
        new_response.json.return_value = {"capabilities": ["completion", "vision"]}

        def show(*_args, **_kwargs):
            if not started.is_set():
                started.set()
                release.wait(timeout=2)
                return old_response
            return new_response

        result = []
        with patch("nexo.ollama_client.requests.post", side_effect=show) as mocked_post:
            thread = threading.Thread(target=lambda: result.append(client.show_model("vision")))
            thread.start()
            self.assertTrue(started.wait(timeout=2))
            client.invalidate_model_cache("vision")
            release.set()
            thread.join(timeout=2)
            self.assertIn("vision", client.show_model("vision").capabilities)

        self.assertEqual(result[0].capabilities, ("completion",))
        self.assertEqual(mocked_post.call_count, 2)

    def test_ollama_provider_forwards_model_request_contract(self) -> None:
        client = MagicMock(spec=OllamaClient)
        client.chat.return_value = "respuesta"
        provider = OllamaProvider(alias="local_default", model="llama3", client=client)

        response = provider.generate(
            ModelRequest(
                alias="local_default",
                model="llama3",
                messages=[{"role": "user", "content": "hola"}],
                max_output_tokens=64,
                json_mode=True,
                advanced={"temperature": 0.2, "options": {"top_p": 0.9}, "keep_alive": "10m"},
            )
        )

        self.assertEqual(response.content, "respuesta")
        kwargs = client.chat.call_args.kwargs
        self.assertEqual(kwargs["max_output_tokens"], 64)
        self.assertTrue(kwargs["json_mode"])
        self.assertEqual(kwargs["options"], {"temperature": 0.2, "top_p": 0.9})
        self.assertEqual(kwargs["extra_payload"], {"keep_alive": "10m"})


if __name__ == "__main__":
    unittest.main()
