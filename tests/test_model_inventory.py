from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexo.config import Settings
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_inventory import ModelInventoryService
from nexo.model_targets import (
    AUTO_MODEL_TARGET,
    ConversationModelSettings,
    ConversationModelSettingsService,
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
    model_target_id,
    validate_model_target_id,
)
from nexo.models import ModelProfile, ModelRegistry
from nexo.ollama_client import OllamaClient


class _InventoryHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        del format, args

    @property
    def state(self) -> SimpleNamespace:
        return self.server.state  # type: ignore[attr-defined,no-any-return]

    def _json(self, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self.state.requests.append(("GET", self.path))
        if self.path == "/api/tags":
            self._json(
                {
                    "models": [
                        {"name": "gemma3:latest"},
                        {"name": "gemma3:latest"},
                        {"name": "qwen:latest"},
                    ]
                }
            )
            return
        if self.path.startswith("/v1/models"):
            capabilities = self.state.model_capabilities
            self._json(
                {
                    "data": [
                        {
                            "id": "claude-test",
                            "display_name": "Claude Test",
                            "capabilities": capabilities,
                        }
                    ],
                    "has_more": False,
                }
            )
            return
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length)
        self.state.requests.append(("POST", self.path))
        if self.path == "/api/show":
            model = json.loads(body)["model"]
            capabilities = ["completion", "vision"] if model == "gemma3:latest" else ["completion"]
            self._json({"capabilities": capabilities, "details": {"family": "test"}})
            return
        self.send_error(404)


class _TargetLookup:
    def __init__(self, target: ModelTarget = AUTO_MODEL_TARGET) -> None:
        self.target = target

    def resolve_target(self, target_id: str) -> ModelTargetBinding:
        assert target_id == self.target.target_id
        return ModelTargetBinding(self.target, "profile")

    def local_fallbacks(self, *, exclude_target_id: str = "") -> tuple[ModelTarget, ...]:
        del exclude_target_id
        return (AUTO_MODEL_TARGET,)


def test_model_target_contract_rejects_inconsistent_identity_and_empty_name() -> None:
    with pytest.raises(ValueError, match="auto"):
        ModelTarget(
            target_id="auto",
            provider="ollama",
            model="auto",
            display_name="Auto",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=ModelTargetScope.LOCAL,
            ready=True,
        )
    with pytest.raises(ValueError, match="target_id"):
        ModelTarget(
            target_id="ollama:other",
            provider="ollama",
            model="qwen",
            display_name="Qwen",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=ModelTargetScope.LOCAL,
            ready=True,
        )
    with pytest.raises(ValueError, match="display_name"):
        ModelTarget(
            target_id="ollama:qwen",
            provider="ollama",
            model="qwen",
            display_name=" ",
            origin=ModelTargetOrigin.CONFIGURED,
            scope=ModelTargetScope.LOCAL,
            ready=True,
        )


def test_model_settings_resolves_typed_dict_and_legacy_scope_shapes() -> None:
    service = ConversationModelSettingsService(_TargetLookup())
    typed = SimpleNamespace(schema_version=2, model_settings=ConversationModelSettings())
    mapped = SimpleNamespace(
        schema_version=2,
        model_settings={"model_target_id": "auto", "reasoning_effort": "high"},
    )
    legacy = SimpleNamespace(
        schema_version=2,
        model_target_id="auto",
        reasoning_effort="low",
    )
    assert service.resolve(typed).reasoning_effort.value == "medium"
    assert service.resolve(mapped).reasoning_effort.value == "high"
    assert service.resolve(legacy).reasoning_effort.value == "low"
    assert service.change(typed, turn_in_progress=True).applies_next_turn


def test_model_settings_rejects_unready_invalid_effort_and_missing_identity() -> None:
    blocked = ModelTarget(
        target_id="ollama:qwen",
        provider="ollama",
        model="qwen",
        display_name="Qwen",
        origin=ModelTargetOrigin.CONFIGURED,
        scope=ModelTargetScope.LOCAL,
        ready=False,
    )
    service = ConversationModelSettingsService(_TargetLookup(blocked))
    scope = SimpleNamespace(schema_version=2, model_target_id=blocked.target_id, conversation_id="")
    with pytest.raises(ValueError, match="no esta listo"):
        service.resolve(scope)
    with pytest.raises(ValueError, match="ReasoningEffort"):
        ConversationModelSettingsService(_TargetLookup()).validate_effort("turbo")
    with pytest.raises(ValueError, match="conversation_id"):
        ConversationModelSettingsService(_TargetLookup()).begin_turn(
            SimpleNamespace(schema_version=2, model_target_id="auto", conversation_id=" ")
        )
    with pytest.raises(ValueError, match="schema v2"):
        ConversationModelSettingsService(_TargetLookup()).resolve(SimpleNamespace(schema_version=1))


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("1provider", "model"),
        ("bad@provider", "model"),
        ("ollama", "m" * 385),
    ],
)
def test_model_target_id_rejects_provider_shape_and_length(provider: str, model: str) -> None:
    with pytest.raises(ValueError):
        model_target_id(provider, model)


@pytest.mark.parametrize("target_id", ["ollama", "ollama:qwen\n"])
def test_validate_model_target_id_rejects_missing_separator_and_controls(target_id: str) -> None:
    with pytest.raises(ValueError):
        validate_model_target_id(target_id)


@pytest.fixture
def inventory_server():
    state = SimpleNamespace(
        requests=[],
        model_capabilities={
            "files": {"supported": True},
            "image_input": {"supported": True},
            "pdf_input": {"supported": True},
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _InventoryHandler)
    server.state = state  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _registry(base_url: str) -> ModelRegistry:
    return ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": "auto",
                "allow_runtime_switching": True,
                "fallback_order": ["local_default", "local_fast", "cloud_fallback"],
            },
            "local_default": {"provider": "ollama", "model": "gemma3:latest"},
            "local_fast": {"provider": "ollama", "model": "qwen:latest"},
            "cloud_fallback": {
                "provider": "anthropic",
                "model": "claude-test",
                "base_url": base_url,
            },
        },
        fallback_model="gemma3:latest",
    )


def _inventory(
    base_url: str,
    *,
    allow_cloud: bool,
    ask_before_cloud: bool,
    cloud_contact_policy=None,
) -> ModelInventoryService:
    settings = Settings(
        ollama_base_url=base_url,
        ollama_model="gemma3:latest",
        allow_cloud_fallback=allow_cloud,
        ask_before_cloud=ask_before_cloud,
    )
    registry = _registry(base_url)
    ollama = OllamaClient(base_url=base_url, model="gemma3:latest", timeout_seconds=2)
    providers = ProviderRegistry.from_settings(settings, registry, ollama_client=ollama)
    return ModelInventoryService(
        settings=settings,
        model_registry=registry,
        provider_registry=providers,
        ollama_client=ollama,
        ttl_seconds=60,
        cloud_contact_policy=cloud_contact_policy,
    )


def test_inventory_deduplicates_and_uses_ollama_show_vision(monkeypatch, inventory_server) -> None:
    base_url, state = inventory_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)
    targets = inventory.list_targets()

    gemma = next(item for item in targets if item.target_id == "ollama:gemma3:latest")
    assert gemma.origin is ModelTargetOrigin.CONFIGURED
    assert gemma.ready is True
    assert "image" not in gemma.capabilities
    assert any(path == "/api/show" for _method, path in state.requests)
    assert len([item for item in targets if item.target_id == gemma.target_id]) == 1
    anthropic = next(item for item in targets if item.target_id == "anthropic:claude-test")
    assert {"image", "pdf", "files"}.issubset(anthropic.capabilities)
    assert anthropic.discovery_verified is True
    assert sum(path.startswith("/v1/models") for _method, path in state.requests) == 1
    for target in targets:
        assert validate_model_target_id(target.target_id) == target.target_id
        assert inventory.resolve_target(target.target_id).target == target


def test_configured_anthropic_ask_is_selectable_without_models_contact(monkeypatch, inventory_server) -> None:
    base_url, state = inventory_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=True)
    targets = inventory.list_targets()
    anthropic = next(item for item in targets if item.target_id == "anthropic:claude-test")
    assert anthropic.ready is True
    assert anthropic.blocker == ""
    assert {"chat", "streaming", "image", "pdf"}.issubset(anthropic.capabilities)
    assert "files" not in anthropic.capabilities
    assert anthropic.discovery_verified is False
    assert not any(path.startswith("/v1/models") for _method, path in state.requests)
    assert inventory.resolve_target(anthropic.target_id).profile_alias == "cloud_fallback"


def test_anthropic_inventory_keeps_static_native_caps_without_inventing_files(monkeypatch, inventory_server) -> None:
    base_url, state = inventory_server
    state.model_capabilities = None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)

    anthropic = next(item for item in inventory.list_targets() if item.target_id == "anthropic:claude-test")

    assert {"image", "pdf"}.issubset(anthropic.capabilities)
    assert "files" not in anthropic.capabilities
    assert anthropic.discovery_verified is True


def test_anthropic_inventory_honors_explicit_negative_model_capabilities(monkeypatch, inventory_server) -> None:
    base_url, state = inventory_server
    state.model_capabilities = {
        "files": {"supported": False},
        "image_input": {"supported": False},
        "pdf_input": {"supported": False},
    }
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)

    anthropic = next(item for item in inventory.list_targets() if item.target_id == "anthropic:claude-test")

    assert anthropic.ready is True
    assert anthropic.discovery_verified is True
    assert {"image", "pdf", "files"}.isdisjoint(anthropic.capabilities)


def test_explicit_conversation_policy_can_authorize_cloud_inventory(monkeypatch, inventory_server) -> None:
    base_url, state = inventory_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(
        base_url,
        allow_cloud=True,
        ask_before_cloud=True,
        cloud_contact_policy=lambda _profile: True,
    )
    anthropic = next(item for item in inventory.list_targets() if item.target_id == "anthropic:claude-test")
    assert anthropic.ready is True
    assert any(path.startswith("/v1/models") for _method, path in state.requests)


def test_cloud_inventory_never_contacts_without_credential(inventory_server) -> None:
    base_url, state = inventory_server
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)
        targets = inventory.list_targets()
    anthropic = next(item for item in targets if item.target_id == "anthropic:claude-test")
    assert anthropic.ready is False
    assert "credencial" in anthropic.blocker
    assert not any(path.startswith("/v1/models") for _method, path in state.requests)


def test_cache_and_explicit_invalidation(monkeypatch, inventory_server) -> None:
    base_url, state = inventory_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)
    inventory.list_targets()
    first_count = len(state.requests)
    inventory.list_targets()
    assert len(state.requests) == first_count
    inventory.invalidate()
    inventory.list_targets()
    assert len(state.requests) > first_count


def test_conversation_settings_validate_v2_and_next_turn(monkeypatch, inventory_server) -> None:
    base_url, _state = inventory_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)
    service = ConversationModelSettingsService(inventory)
    scope = SimpleNamespace(
        schema_version=2,
        conversation_id="conversation-1",
        model_target_id="auto",
        reasoning_effort="medium",
    )
    change = service.change(
        scope,
        model_target_id="ollama:gemma3:latest",
        reasoning_effort="xhigh",
        turn_in_progress=True,
    )
    assert change.applies_next_turn is True
    assert change.settings.reasoning_effort.value == "xhigh"
    plan = service.plan(change.settings, allow_runtime_switching=True)
    assert plan.primary.target_id == "ollama:gemma3:latest"
    assert all(target.scope.value == "local" for target in plan.local_fallbacks)


def test_conversation_settings_reject_v1_and_unknown_target(monkeypatch, inventory_server) -> None:
    base_url, _state = inventory_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-inventory-secret-123456")
    service = ConversationModelSettingsService(_inventory(base_url, allow_cloud=False, ask_before_cloud=True))
    with pytest.raises(ValueError, match="schema v2"):
        service.resolve(SimpleNamespace(schema_version=1))
    with pytest.raises(ValueError, match="desconocido"):
        service.change(
            SimpleNamespace(schema_version=2, model_target_id="auto", reasoning_effort="medium"),
            model_target_id="anthropic:no-existe",
        )


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high", "xhigh"])
def test_conversation_settings_accept_every_reasoning_effort(effort: str, inventory_server) -> None:
    base_url, _state = inventory_server
    service = ConversationModelSettingsService(_inventory(base_url, allow_cloud=False, ask_before_cloud=True))
    resolved = service.resolve(
        SimpleNamespace(
            schema_version=2,
            conversation_id="conversation-1",
            model_target_id="auto",
            reasoning_effort=effort,
        )
    )
    assert resolved.reasoning_effort.value == effort


@pytest.mark.parametrize(
    "target_id",
    [
        "auto",
        "anthropic:claude-test",
        "ollama:qwen2.5:latest",
        "openai_compatible:org/model-name",
        "llamacpp:qwen.gguf",
    ],
)
def test_shared_model_target_validator_accepts_real_names(target_id: str) -> None:
    assert validate_model_target_id(target_id) == target_id


@pytest.mark.parametrize(
    "target_id",
    [
        "unknown:model",
        "anthropic:",
        "anthropic:model with space",
        "anthropic:http://evil.example/model",
        "anthropic:provider:/root/model",
        "anthropic:C:/Users/private/model",
        "anthropic:org/../private",
        "anthropic:org/secret/model",
        "anthropic:org\\model",
        "anthropic:model\nother",
        " anthropic:model",
        f"anthropic:{'x' * 385}",
    ],
)
def test_shared_model_target_validator_rejects_unpersistable_values(target_id: str) -> None:
    with pytest.raises(ValueError):
        validate_model_target_id(target_id)


def test_model_target_builder_and_persistence_validator_are_identical() -> None:
    target_id = model_target_id("ANTHROPIC", "team/model:2026")
    assert target_id == "anthropic:team/model:2026"
    assert validate_model_target_id(target_id) == target_id


def test_blocked_cloud_inventory_and_health_never_resolve_credentials(monkeypatch, inventory_server) -> None:
    base_url, _ = inventory_server
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    inventory = _inventory(base_url, allow_cloud=True, ask_before_cloud=False)

    with patch("nexo.models._resolve_credential", side_effect=AssertionError("unexpected keyring access")) as resolve:
        cloud = [target for target in inventory.list_targets(force=True) if target.scope is ModelTargetScope.CLOUD]
        assert cloud and all(not target.ready for target in cloud)
        assert not inventory.provider_registry.health_for_alias("cloud_fallback").available

    resolve.assert_not_called()


def test_remote_ollama_is_not_discovered_as_local_by_inventory() -> None:
    endpoint = "https://api.example.com"
    settings = Settings(ollama_base_url=endpoint, model_privacy_mode="privacy_strict")
    registry = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="fixture"),
        local_fast=ModelProfile(provider="none", model=""),
        cloud_fallback=ModelProfile(provider="none", model=""),
    )
    client = OllamaClient(base_url=endpoint, model="fixture")
    inventory = ModelInventoryService(
        settings=settings,
        model_registry=registry,
        provider_registry=ProviderRegistry.from_settings(settings, registry, ollama_client=client),
        ollama_client=client,
    )
    with (
        patch.object(client, "list_models", side_effect=AssertionError("unexpected remote catalog")) as list_models,
        patch.object(client, "show_model", side_effect=AssertionError("unexpected remote model details")) as show_model,
    ):
        (target,) = inventory.list_targets(force=True)
    assert target.scope is ModelTargetScope.CLOUD
    assert not target.ready and not target.discovery_verified
    list_models.assert_not_called()
    show_model.assert_not_called()
