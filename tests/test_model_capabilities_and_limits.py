"""Pruebas de perfiles de capacidades, limites y justificacion de seleccion (I7.2)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from nexo.commands.model_rendering import render_model_status
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.http_handlers.model_payloads import models_status_payload
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_inventory import ModelInventoryService
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import ModelRegistry
from nexo.ollama_client import OllamaModelInfo
from tests.fake_model_providers import FakeLlamaCppProvider, FakeOllamaProvider, FakeOpenAICompatibleProvider


def _registry(
    *, mode: str = "auto", default_backend: str = "local_default", allow_switching: bool = True
) -> ModelRegistry:
    return ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": mode,
                "default_backend": default_backend,
                "allow_runtime_switching": allow_switching,
                "fallback_order": ["local_fast", "local_default", "local_cpp", "cloud_fallback"],
            },
            "local_fast": {"provider": "ollama", "model": "llama3.2", "max_context_tokens": 4096},
            "local_default": {"provider": "ollama", "model": "deepseek", "max_context_tokens": 8192},
            "local_cpp": {
                "provider": "llamacpp",
                "model": "qwen.gguf",
                "enabled": True,
                "base_url": "http://127.0.0.1:8080",
                "max_context_tokens": 32768,
            },
            "cloud_fallback": {
                "provider": "openai_compatible",
                "model": "gpt-4.1-mini",
                "enabled": True,
                "base_url": "https://api.openai.com/v1",
                "api_key_env": "OPENAI_API_KEY",
                "max_context_tokens": 128000,
            },
        },
        fallback_model="llama3",
    )


def _providers(registry: ModelRegistry) -> ProviderRegistry:
    fast = FakeOllamaProvider(alias="local_fast", model="llama3.2")
    fast.supports_tools = lambda: False  # type: ignore[method-assign]
    default = FakeOllamaProvider(alias="local_default", model="deepseek", tool_scripts=((),))
    cpp = FakeLlamaCppProvider(alias="local_cpp", model="qwen.gguf", available=True, tool_scripts=((),))
    cloud = FakeOpenAICompatibleProvider(alias="cloud_fallback", model="gpt-4.1-mini", tool_scripts=((),))
    return ProviderRegistry(
        model_registry=registry,
        providers={
            "local_fast": fast,
            "local_default": default,
            "local_cpp": cpp,
            "cloud_fallback": cloud,
        },
    )


def test_selection_respects_tools_context_budget_cloud_gate_and_explains_decision(tmp_path: Path) -> None:
    registry = _registry()
    bench_path = tmp_path / "bench.json"
    bench_path.write_text(
        json.dumps({"aliases": {"local_cpp": {"schema_valid_rate": 1.0, "available": True}}}),
        encoding="utf-8",
    )
    policy = ModelSelectionPolicy(
        settings=Settings(model_privacy_mode="local_only", allow_cloud_fallback=False),
        model_registry=registry,
        providers=_providers(registry),
        benchmark_path=bench_path,
    )

    cap_fast = policy.capability_profile("local_fast")
    cap_cpp = policy.capability_profile("local_cpp")
    cap_cloud = policy.capability_profile("cloud_fallback")
    assert cap_fast.supports_tools is False
    assert cap_fast.cost_tier == "free_local"
    assert cap_cpp.schema_constrained_verified is True
    assert cap_cloud.cloud_egress is True
    assert cap_cloud.cost_tier == "paid_cloud"
    assert "local-first" in cap_cloud.blocker

    # Pide tools en consulta corta: local_fast se excluye y sube a local_default
    d_tools = policy.choose(
        requested_alias="local_fast",
        task_reason="consulta_general_corta",
        requires_tools=True,
        max_cost_tier="free_local",
    )
    assert d_tools.selected_alias != "local_fast"
    assert d_tools.justification["excluded_reasons"]["local_fast"] == "missing_capability:tools"  # type: ignore[index]
    assert d_tools.justification["excluded_reasons"]["cloud_fallback"] == "cloud_permission_blocked"  # type: ignore[index]
    assert d_tools.justification["budget_within_limit"] is True

    # Pide 16000 tokens de contexto con presupuesto free_local: local_default (8192) no cabe, sube a local_cpp (32768)
    d_ctx = policy.choose(
        requested_alias="local_default",
        task_reason="consulta_media",
        approx_prompt_tokens=16000,
        max_cost_tier="free_local",
    )
    assert d_ctx.selected_alias == "local_cpp"
    assert "context_overflow" in d_ctx.justification["excluded_reasons"]["local_default"]  # type: ignore[operator,index]

    # Salida restringida sin verificacion previa rechaza local_default y elige local_cpp (verificado en benchmark)
    d_constrained = policy.choose(
        requested_alias="local_default",
        task_reason="consulta_media",
        max_cost_tier="free_local",
        requires_constrained_output=True,
    )
    assert d_constrained.selected_alias == "local_cpp"
    assert d_constrained.justification["excluded_reasons"]["local_default"] == "constrained_output_unverified"  # type: ignore[index]


def test_manual_selection_is_respected_and_reports_capability_gap() -> None:
    registry = _registry(mode="manual", default_backend="local_fast", allow_switching=False)
    policy = ModelSelectionPolicy(
        settings=Settings(model_privacy_mode="local_only", allow_cloud_fallback=False),
        model_registry=registry,
        providers=_providers(registry),
    )
    decision = policy.choose(
        requested_alias="local_default",
        task_reason="refactor",
        reasoning_effort=ReasoningEffort.HIGH,
        requires_tools=True,
    )
    assert decision.mode == "manual"
    assert decision.selected_alias == "local_fast"
    assert decision.justification["user_selection_respected"] is True
    assert decision.justification["capability_gap"] == "missing_capability:tools"


def test_inventory_exposes_tools_and_surfaces_render_justification() -> None:
    registry = _registry()
    providers = _providers(registry)

    class _OllamaStub:
        def list_models(self, *, force: bool = False):
            del force
            return ("llama3.2",)

        def show_model(self, model: str, *, force: bool = False):
            del force
            return OllamaModelInfo(
                model=model,
                capabilities=("completion", "tools", "vision"),
                template_digest="abc123",
            )

    inventory = ModelInventoryService(
        settings=Settings(model_privacy_mode="local_only", allow_cloud_fallback=False),
        model_registry=registry,
        provider_registry=providers,
        ollama_client=_OllamaStub(),  # type: ignore[arg-type]
    )
    targets = inventory.list_targets()
    discovered = next(item for item in targets if item.model == "llama3.2")
    assert "tools" in discovered.capabilities
    assert "image" not in discovered.capabilities

    policy = ModelSelectionPolicy(settings=Settings(), model_registry=registry, providers=providers)
    snap = policy.selection_snapshot(requested_alias="local_default")
    rendered = render_model_status(
        SimpleNamespace(model_registry=registry, model_runtime=snap, model_caller=None), snapshot=snap
    )
    assert "Justificación:" in rendered
    assert "Capacidades:" in rendered
    payload = models_status_payload(
        SimpleNamespace(_model_caller=lambda: SimpleNamespace(selection_snapshot=lambda: snap))
    )
    assert payload["last_justification"]["selected_alias"] == snap["last_justification"]["selected_alias"]  # type: ignore[index]
