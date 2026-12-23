"""Regresion A15 (informe #25 5.3): endpoint ollama remoto clasificado local.

Un Ollama configurado contra un endpoint remoto, con un modelo sin sufijo
cloud, se clasificaba LOCAL y el envio se permitia incluso en privacy_strict.
El transporte que sale del host es egress: ahora la clasificacion de cloud
considera el base_url efectivo (perfil o settings/OLLAMA_BASE_URL) y el gate
de call-time exige la misma visibilidad/aprobacion que cloud.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_caller import ModelCaller
from nexo.models import (
    ModelProfile,
    ModelRegistry,
    is_cloud_egress_profile,
    is_cloud_egress_provider,
    with_effective_ollama_base_url,
)
from nexo.ollama_client import ChatClientError, OllamaClient


def _ollama_profile(**kwargs) -> ModelProfile:
    base = {"provider": "ollama", "model": "llama3", "alias": "local_default"}
    base.update(kwargs)
    return ModelProfile(**base)


def test_remote_ollama_endpoint_classifies_as_cloud_egress() -> None:
    assert is_cloud_egress_provider("ollama", "llama3", base_url="http://10.0.0.5:11434")
    assert is_cloud_egress_provider("ollama", "llama3", base_url="https://ollama.interno.corp")
    assert is_cloud_egress_profile(_ollama_profile(base_url="http://192.168.1.10:11434"))


def test_local_or_missing_ollama_endpoint_stays_local() -> None:
    assert not is_cloud_egress_provider("ollama", "llama3")
    assert not is_cloud_egress_provider("ollama", "llama3", base_url="")
    assert not is_cloud_egress_provider("ollama", "llama3", base_url="http://localhost:11434")
    assert not is_cloud_egress_provider("ollama", "llama3", base_url="http://127.0.0.1:11434")
    assert not is_cloud_egress_profile(_ollama_profile())


def test_cloud_model_suffix_still_classifies_regardless_of_endpoint() -> None:
    assert is_cloud_egress_provider("ollama", "gpt-oss:120b-cloud")
    assert is_cloud_egress_provider("ollama", "gpt-oss:120b-cloud", base_url="http://localhost:11434")


def test_with_effective_ollama_base_url_stamps_only_remote_endpoints() -> None:
    registry = ModelRegistry(
        local_default=_ollama_profile(),
        local_fast=_ollama_profile(model="llama3:8b", alias="local_fast"),
        cloud_fallback=ModelProfile(provider="openai", model="gpt-x", alias="cloud_fallback"),
        extra_profiles=(_ollama_profile(model="mistral", alias="extra_ollama"),),
    )

    intact = with_effective_ollama_base_url(registry, "http://localhost:11434")
    assert intact is registry
    assert with_effective_ollama_base_url(registry, "") is registry

    stamped = with_effective_ollama_base_url(registry, "http://10.0.0.5:11434")
    assert stamped.local_default.base_url == "http://10.0.0.5:11434"
    assert stamped.local_fast.base_url == "http://10.0.0.5:11434"
    assert stamped.extra_profiles[0].base_url == "http://10.0.0.5:11434"
    # El perfil cloud no es ollama: intacto.
    assert stamped.cloud_fallback.base_url == ""
    # Y el registry estampado ya clasifica esos perfiles como egress cloud.
    assert is_cloud_egress_profile(stamped.local_default)
    assert is_cloud_egress_profile(stamped.extra_profiles[0])


def test_explicit_profile_base_url_is_not_overwritten() -> None:
    registry = ModelRegistry(
        local_default=_ollama_profile(base_url="http://172.16.0.9:11434"),
        local_fast=_ollama_profile(model="llama3:8b", alias="local_fast"),
        cloud_fallback=ModelProfile(provider="openai", model="gpt-x", alias="cloud_fallback"),
    )
    stamped = with_effective_ollama_base_url(registry, "http://10.0.0.5:11434")
    assert stamped.local_default.base_url == "http://172.16.0.9:11434"
    assert stamped.local_fast.base_url == "http://10.0.0.5:11434"


def test_privacy_strict_uses_explicit_ollama_endpoint_for_actual_dispatch(tmp_path, monkeypatch) -> None:
    external = "https://api.example.com"
    local = "http://127.0.0.1:12345"
    settings = Settings(ollama_base_url=external, model_privacy_mode="privacy_strict")
    registry = ModelRegistry(
        local_default=_ollama_profile(base_url=local),
        local_fast=_ollama_profile(alias="local_fast"),
        cloud_fallback=ModelProfile(provider="none", model=""),
    )
    response = Mock(status_code=200)
    response.json.return_value = {"message": {"content": "synthetic"}}
    post = Mock(return_value=response)
    get = Mock(side_effect=AssertionError("unexpected catalog request"))
    monkeypatch.setattr("nexo.ollama_client.requests.post", post)
    monkeypatch.setattr("nexo.ollama_client.requests.get", get)
    caller = ModelCaller(
        client=OllamaClient(base_url=external, model="llama3"),
        settings=settings,
        model_registry=registry,
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )
    result = caller.call_model([{"role": "user", "content": "synthetic"}], "local_default")
    assert result.response == "synthetic"
    assert post.call_args.args == (f"{local}/api/chat",)
    get.assert_not_called()


def test_privacy_strict_blocks_inherited_remote_ollama_after_reload(tmp_path, monkeypatch) -> None:
    endpoint = "https://api.example.com"
    settings = Settings(ollama_base_url=endpoint, model_privacy_mode="privacy_strict")
    registry = ModelRegistry(
        local_default=_ollama_profile(),
        local_fast=_ollama_profile(alias="local_fast"),
        cloud_fallback=ModelProfile(provider="none", model=""),
    )
    get = Mock(side_effect=AssertionError("unexpected catalog request"))
    post = Mock(side_effect=AssertionError("unexpected model dispatch"))
    monkeypatch.setattr("nexo.ollama_client.requests.get", get)
    monkeypatch.setattr("nexo.ollama_client.requests.post", post)
    caller = ModelCaller(
        client=OllamaClient(base_url=endpoint, model="llama3"),
        settings=settings,
        model_registry=registry,
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )
    caller.reload_registry(registry)
    assert caller.model_candidates("local_default") == []
    with pytest.raises(ChatClientError):
        caller.call_model([{"role": "user", "content": "synthetic"}], "local_default")
    with pytest.raises(ChatClientError, match="Cloud bloqueado"):
        caller.call_profile([{"role": "user", "content": "synthetic"}], registry.local_default)
    assert not ProviderRegistry.from_settings(settings, registry).health_for_alias("local_default").available
    get.assert_not_called()
    post.assert_not_called()
