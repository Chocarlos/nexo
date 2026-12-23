from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import requests

from nexo.llm_providers.base import ModelRequest, ProviderError
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider
from nexo.ollama_client import ChatClientError, ChatResult


def test_healthcheck_models_probe_sends_authorization_header(monkeypatch) -> None:
    token = "sk-provider-health-1234567890abcdef"
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"data": [{"id": "gpt-test"}]}

    monkeypatch.setenv("NEXO_TEST_OPENAI_KEY", token)
    with patch("nexo.llm_providers.openai_compatible_provider.requests.get", return_value=response) as get:
        health = provider.healthcheck()

    assert health.available is True
    headers = get.call_args.kwargs["headers"]
    assert headers["Authorization"] == f"Bearer {token}"
    response.close.assert_called_once_with()


def test_list_models_closes_every_response_when_trying_fallback_endpoint() -> None:
    provider = OpenAICompatibleProvider(
        alias="local",
        model="gpt-test",
        base_url="http://127.0.0.1:1234",
        require_api_key=False,
    )
    failed = MagicMock()
    failed.raise_for_status.side_effect = requests.HTTPError("not found")
    succeeded = MagicMock()
    succeeded.raise_for_status.return_value = None
    succeeded.json.return_value = {"data": [{"id": "gpt-test"}]}

    with patch(
        "nexo.llm_providers.openai_compatible_provider.requests.get",
        side_effect=[failed, succeeded],
    ):
        models = provider.list_models()

    assert [model.model for model in models] == ["gpt-test"]
    failed.close.assert_called_once_with()
    succeeded.close.assert_called_once_with()


def test_generate_redacts_client_exception_message() -> None:
    secret = "sk-provider-generate-1234567890abcdef"
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.side_effect = RuntimeError(f"body leaked {secret}")

    with pytest.raises(ProviderError) as ctx:
        provider.generate(ModelRequest(alias="cloud_fallback", messages=[], model="gpt-test"))

    rendered = str(ctx.value)
    assert secret not in rendered
    assert "[REDACTED" in rendered


def test_generate_does_not_send_response_format_by_default() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content="Hola!")

    provider.generate(
        ModelRequest(
            alias="cloud_fallback", messages=[{"role": "user", "content": "hola"}], model="gpt-test", json_mode=False
        )
    )

    extra_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"]
    assert extra_payload is None or "response_format" not in extra_payload


def test_generate_injects_json_instruction_when_json_mode_requested_without_keyword() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content='{"ok": true}')

    provider.generate(
        ModelRequest(
            alias="cloud_fallback", messages=[{"role": "user", "content": "hola"}], model="gpt-test", json_mode=True
        )
    )

    sent_messages = provider.client.chat_detailed.call_args.args[0]
    extra_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"]
    assert extra_payload["response_format"] == {"type": "json_object"}
    assert any("json" in msg["content"].lower() for msg in sent_messages)


def test_generate_prefers_wire_usage_over_approximations() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(
        content="Hola!", prompt_tokens=42, output_tokens=7, finish_reason="stop"
    )

    response = provider.generate(
        ModelRequest(alias="cloud_fallback", messages=[{"role": "user", "content": "hola"}], model="gpt-test")
    )

    assert response.prompt_tokens == 42
    assert response.output_tokens == 7


def test_generate_falls_back_to_approximations_without_usage() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content="Hola!")

    response = provider.generate(
        ModelRequest(alias="cloud_fallback", messages=[{"role": "user", "content": "hola"}], model="gpt-test")
    )

    assert response.prompt_tokens > 0  # aproximacion local
    assert response.output_tokens > 0


def test_json_mode_auto_degrades_to_prompt_instruction_on_rejection() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    rejection = ChatClientError("No se pudo completar la peticion. Detalle: response_format json_object not supported")
    provider.client.chat_detailed.side_effect = [
        rejection,
        ChatResult(content='{"ok": true}'),
    ]

    response = provider.generate(
        ModelRequest(
            alias="cloud_fallback", messages=[{"role": "user", "content": "hola"}], model="gpt-test", json_mode=True
        )
    )

    assert response.content == '{"ok": true}'
    assert provider.client.chat_detailed.call_count == 2
    retry_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"]
    assert retry_payload is None or "response_format" not in retry_payload
    retry_messages = provider.client.chat_detailed.call_args.args[0]
    assert any("json" in msg["content"].lower() for msg in retry_messages)


def test_json_mode_on_does_not_degrade_on_rejection() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.side_effect = ChatClientError(
        "No se pudo completar la peticion. Detalle: response_format not supported"
    )

    with pytest.raises(ProviderError):
        provider.generate(
            ModelRequest(
                alias="cloud_fallback",
                messages=[{"role": "user", "content": "hola"}],
                model="gpt-test",
                json_mode=True,
                advanced={"json_mode": "on"},
            )
        )
    assert provider.client.chat_detailed.call_count == 1


def test_json_mode_off_never_sends_response_format() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.return_value = ChatResult(content='{"ok": true}')

    provider.generate(
        ModelRequest(
            alias="cloud_fallback",
            messages=[{"role": "user", "content": "hola"}],
            model="gpt-test",
            json_mode=True,
            advanced={"json_mode": "off"},
        )
    )

    extra_payload = provider.client.chat_detailed.call_args.kwargs["extra_payload"]
    assert extra_payload is None or "response_format" not in extra_payload
    sent_messages = provider.client.chat_detailed.call_args.args[0]
    assert any("json" in msg["content"].lower() for msg in sent_messages)


def test_json_mode_auto_ignores_unrelated_rejections() -> None:
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_TEST_OPENAI_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.side_effect = ChatClientError(
        "No se pudo completar la peticion. Detalle: 503 upstream"
    )

    with pytest.raises(ProviderError):
        provider.generate(
            ModelRequest(
                alias="cloud_fallback", messages=[{"role": "user", "content": "hola"}], model="gpt-test", json_mode=True
            )
        )
    assert provider.client.chat_detailed.call_count == 1
