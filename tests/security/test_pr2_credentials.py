from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

from nexo.llm_providers.base import ModelRequest, ProviderError
from nexo.llm_providers.openai_compatible_provider import OpenAICompatibleProvider


def test_provider_error_redacts_distinctive_header_key_from_exception_and_logs(caplog) -> None:
    secret = "sk-live-PR2DISTINCTIVEKEY0987654321"
    provider = OpenAICompatibleProvider(
        alias="cloud_fallback",
        model="gpt-test",
        base_url="https://api.example.test/v1",
        api_key_env="NEXO_PR2_FAKE_KEY",
    )
    provider.client = MagicMock()
    provider.client.chat_detailed.side_effect = RuntimeError(f"request failed: Authorization: Bearer {secret}")

    with caplog.at_level(logging.DEBUG), pytest.raises(ProviderError) as raised:
        provider.generate(ModelRequest(alias="cloud_fallback", messages=[], model="gpt-test"))

    assert secret not in str(raised.value)
    assert secret not in caplog.text
    assert "[REDACTED" in str(raised.value)
