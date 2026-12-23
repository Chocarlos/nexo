"""El caller publico conserva el manifiesto nativo hasta el provider real del contrato."""

from unittest.mock import Mock

import pytest

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.llm_providers.base import ToolCall, ToolDefinition
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_caller import ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from tests.fake_model_providers import FakeOllamaProvider, FakeOpenAICompatibleProvider
from tests.test_model_caller import FakeOllamaClient


@pytest.mark.parametrize("cloud_ready", [False, True])
def test_public_call_transports_tools_and_returns_native_calls_without_executing(tmp_path, monkeypatch, cloud_ready):
    tool = ToolDefinition(name="read_file", description="Read a bounded project file", parameters={"type": "object"})
    requested = ToolCall(id="read-1", name="read_file", arguments='{"path":"a.py"}')
    provider = FakeOllamaProvider(
        alias="local_default", model="qa-model", response_text="", tool_scripts=((requested,),)
    )
    provider.generate = Mock(wraps=provider.generate)
    monkeypatch.setenv("NEXO_QA_TOOLS_TRANSPORT_KEY", "fake-key-for-no-network-provider")
    cloud = FakeOpenAICompatibleProvider(response_text="Cloud must not replace a native tool request")
    cloud.generate = Mock(wraps=cloud.generate)
    registry = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="qa-model"),
        local_fast=ModelProfile(provider="ollama", model="qa-model"),
        cloud_fallback=ModelProfile(
            provider="openai_compatible",
            model="qa-cloud",
            enabled=cloud_ready,
            base_url="http://127.0.0.1:1/v1",
            api_key_env="NEXO_QA_TOOLS_TRANSPORT_KEY",
        ),
    )
    caller = ModelCaller(
        client=FakeOllamaClient(("qa-model",)),
        settings=Settings(workspace_path=tmp_path, allow_cloud_fallback=cloud_ready),
        model_registry=registry,
        providers=ProviderRegistry(registry, {"local_default": provider, "cloud_fallback": cloud}),
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )
    monkeypatch.setattr(caller, "_cloud_capability_allowed_for_attempt", lambda: cloud_ready)
    result = caller.call_model([{"role": "user", "content": "Inspect the project"}], "local_default", tools=(tool,))
    request = provider.generate.call_args.args[0]
    assert request.tools == (tool,)
    assert result.tool_calls == (requested,)
    assert provider.generate.call_count == 1
    assert cloud.generate.call_count == 0
