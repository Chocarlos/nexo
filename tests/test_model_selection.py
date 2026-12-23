from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import ModelRegistry
from tests.fake_model_providers import (
    FakeLlamaCppProvider,
    FakeOllamaProvider,
    FakeOpenAICompatibleProvider,
)


def _registry() -> ModelRegistry:
    return ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": "auto",
                "default_backend": "local_default",
                "allow_runtime_switching": True,
                "fallback_order": ["local_fast", "local_default", "local_cpp", "cloud_fallback"],
            },
            "local_default": {"provider": "ollama", "model": "deepseek"},
            "local_fast": {"provider": "ollama", "model": "llama3.2"},
            "local_cpp": {
                "provider": "llamacpp",
                "model": "qwen.gguf",
                "enabled": True,
                "base_url": "http://127.0.0.1:8080",
                "performance_profile": "balanced",
            },
            "cloud_fallback": {
                "provider": "openai_compatible",
                "model": "gpt-4.1-mini",
                "enabled": True,
                "base_url": "https://api.openai.com/v1",
                "api_key_env": "OPENAI_API_KEY",
            },
        },
        fallback_model="llama3",
    )


def _providers(registry: ModelRegistry, *, cpp_available: bool = True) -> ProviderRegistry:
    return ProviderRegistry(
        model_registry=registry,
        providers={
            "local_default": FakeOllamaProvider(alias="local_default", model="deepseek"),
            "local_fast": FakeOllamaProvider(alias="local_fast", model="llama3.2"),
            "local_cpp": FakeLlamaCppProvider(alias="local_cpp", model="qwen.gguf", available=cpp_available),
            "cloud_fallback": FakeOpenAICompatibleProvider(alias="cloud_fallback", model="gpt-4.1-mini"),
        },
    )


class ModelSelectionPolicyTests(unittest.TestCase):
    def test_auto_prefers_local_fast_for_simple_query(self) -> None:
        registry = _registry()
        policy = ModelSelectionPolicy(
            settings=Settings(),
            model_registry=registry,
            providers=_providers(registry),
        )

        decision = policy.choose(
            requested_alias="local_default",
            task_reason="consulta_general_corta",
            reasoning_effort=ReasoningEffort.LOW,
        )

        self.assertEqual(decision.mode, "auto")
        self.assertEqual(decision.selected_alias, "local_fast")

    def test_auto_prefers_local_cpp_for_long_analysis_when_healthy(self) -> None:
        registry = _registry()
        policy = ModelSelectionPolicy(
            settings=Settings(),
            model_registry=registry,
            providers=_providers(registry, cpp_available=True),
        )

        decision = policy.choose(
            requested_alias="local_default",
            task_reason="analisis_estructural",
            reasoning_effort=ReasoningEffort.XHIGH,
            approx_prompt_tokens=7000,
        )

        self.assertEqual(decision.selected_alias, "local_cpp")
        self.assertIn("local_cpp", decision.reason)

    def test_manual_respects_backend_even_when_auto_would_choose_other(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                **_registry().to_dict(),
                "model_selection": {
                    "mode": "manual",
                    "default_backend": "local_cpp",
                    "allow_runtime_switching": False,
                    "fallback_order": ["local_default"],
                },
            },
            fallback_model="llama3",
        )
        policy = ModelSelectionPolicy(
            settings=Settings(),
            model_registry=registry,
            providers=_providers(registry),
        )

        decision = policy.choose(
            requested_alias="local_default",
            task_reason="consulta_general_corta",
            reasoning_effort=ReasoningEffort.LOW,
        )

        self.assertEqual(decision.mode, "manual")
        self.assertEqual(decision.selected_alias, "local_cpp")
        self.assertTrue(decision.strict_manual)

    def test_benchmark_recommendation_ignores_unhealthy_alias(self) -> None:
        registry = _registry()
        with tempfile.TemporaryDirectory() as tmp:
            benchmark_path = Path(tmp) / "model_backends.json"
            benchmark_path.write_text(
                json.dumps(
                    {
                        "aliases": {
                            "local_cpp": {
                                "available": True,
                                "recommended_for": ["analisis_estructural"],
                                "json_valid_rate": 0.95,
                                "tokens_per_second": 22.0,
                            },
                            "local_default": {
                                "available": True,
                                "recommended_for": ["analisis_estructural"],
                                "json_valid_rate": 0.70,
                                "tokens_per_second": 8.0,
                            },
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            policy = ModelSelectionPolicy(
                settings=Settings(),
                model_registry=registry,
                providers=_providers(registry, cpp_available=False),
                benchmark_path=benchmark_path,
            )

            decision = policy.choose(
                requested_alias="local_default",
                task_reason="analisis_estructural",
                reasoning_effort=ReasoningEffort.HIGH,
            )

        self.assertEqual(decision.selected_alias, "local_default")


class SelectionSnapshotForceTests(unittest.TestCase):
    """force propaga hasta ProviderRegistry.all_health (perforar la cache de red
    de 15s tras comandos como /keys que no reconstruyen el registry)."""

    def test_force_false_por_defecto(self) -> None:
        registry = _registry()
        providers = _providers(registry)
        policy = ModelSelectionPolicy(settings=Settings(), model_registry=registry, providers=providers)
        with patch.object(providers, "all_health", wraps=providers.all_health) as spy:
            policy.selection_snapshot(requested_alias="local_default")
        spy.assert_called_once_with(force=False)

    def test_force_true_se_propaga(self) -> None:
        registry = _registry()
        providers = _providers(registry)
        policy = ModelSelectionPolicy(settings=Settings(), model_registry=registry, providers=providers)
        with patch.object(providers, "all_health", wraps=providers.all_health) as spy:
            policy.selection_snapshot(requested_alias="local_default", force=True)
        spy.assert_called_once_with(force=True)

    def test_all_health_roto_no_rompe_el_snapshot(self) -> None:
        # selection_snapshot ya envuelve all_health en try/except (linea 137);
        # confirma que force no cambia esa red de seguridad.
        registry = _registry()
        providers = _providers(registry)
        policy = ModelSelectionPolicy(settings=Settings(), model_registry=registry, providers=providers)
        with patch.object(providers, "all_health", side_effect=RuntimeError("red caida")):
            snapshot = policy.selection_snapshot(requested_alias="local_default", force=True)
        self.assertEqual(snapshot["providers"], [])


if __name__ == "__main__":
    unittest.main()
