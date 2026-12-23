from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from nexo.activity import ActivityLogger
from nexo.config import Settings
from nexo.contracts import ReasoningEffort
from nexo.llm_providers.base import (
    ModelRequest,
    NonFallbackProviderError,
    ProviderError,
    add_exception_note_safely,
    block_provider_fallback_safely,
)
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_benchmark import run_backend_benchmark
from nexo.model_caller import ModelCaller
from nexo.model_selection import ModelSelectionPolicy
from nexo.model_targets import (
    ModelTarget,
    ModelTargetBinding,
    ModelTargetOrigin,
    ModelTargetScope,
)
from nexo.models import ModelRegistry
from nexo.ollama_client import ChatClientError
from tests.fake_model_providers import (
    FakeLlamaCppProvider,
    FakeOllamaProvider,
)


def _registry(*, mode: str, allow_runtime_switching: bool) -> ModelRegistry:
    return ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": mode,
                "default_backend": "local_cpp",
                "allow_runtime_switching": allow_runtime_switching,
                "fallback_order": ["local_default", "cloud_fallback"],
            },
            "local_default": {"provider": "ollama", "model": "deepseek"},
            "local_fast": {"provider": "ollama", "model": "llama3.2"},
            "local_cpp": {
                "provider": "llamacpp",
                "model": "qwen.gguf",
                "enabled": True,
                "base_url": "http://127.0.0.1:8080",
            },
            "cloud_fallback": {"provider": "none", "model": ""},
        },
        fallback_model="llama3",
    )


def _caller(
    *,
    mode: str,
    allow_runtime_switching: bool,
    cpp_fail: bool,
    fast_fail: bool = False,
) -> ModelCaller:
    registry = _registry(mode=mode, allow_runtime_switching=allow_runtime_switching)
    providers = ProviderRegistry(
        model_registry=registry,
        providers={
            "local_default": FakeOllamaProvider(alias="local_default", model="deepseek"),
            "local_fast": FakeOllamaProvider(
                alias="local_fast", model="llama3.2", fail_generate=fast_fail, error="fast failed"
            ),
            "local_cpp": FakeLlamaCppProvider(
                alias="local_cpp", model="qwen.gguf", fail_generate=cpp_fail, error="llama.cpp no respondio"
            ),
        },
    )
    settings = Settings()
    policy = ModelSelectionPolicy(
        settings=settings,
        model_registry=registry,
        providers=providers,
    )
    client = MagicMock()
    client.list_models.return_value = ("deepseek", "llama3.2")
    return ModelCaller(
        client=client,
        settings=settings,
        model_registry=registry,
        providers=providers,
        selection_policy=policy,
        activity_logger=ActivityLogger(Path(tempfile.gettempdir()) / "nexo-model-fallback.log"),
    )


class ModelFallbackPolicyTests(unittest.TestCase):
    def test_partial_stream_failure_is_terminal_and_never_mixes_fallback(self) -> None:
        class PartialStreamProvider(FakeLlamaCppProvider):
            def supports_streaming(self) -> bool:
                return True

            def generate(self, request: ModelRequest):
                assert request.stream_callback is not None
                request.stream_callback("partial-cloud")
                raise ProviderError("stream interrupted")

        class CountingFallback(FakeOllamaProvider):
            calls = 0

            def generate(self, request: ModelRequest):
                self.calls += 1
                return super().generate(request)

        registry = _registry(mode="manual", allow_runtime_switching=True)
        fallback = CountingFallback(alias="local_default", model="deepseek")
        providers = ProviderRegistry(
            model_registry=registry,
            providers={
                "local_cpp": PartialStreamProvider(alias="local_cpp", model="qwen.gguf"),
                "local_default": fallback,
            },
        )
        client = MagicMock()
        client.list_models.return_value = ("deepseek",)
        settings = Settings()
        caller = ModelCaller(
            client=client,
            settings=settings,
            model_registry=registry,
            providers=providers,
            selection_policy=ModelSelectionPolicy(settings=settings, model_registry=registry, providers=providers),
            activity_logger=ActivityLogger(Path(tempfile.gettempdir()) / "nexo-model-partial-stream.log"),
        )
        chunks: list[str] = []

        with self.assertRaisesRegex(NonFallbackProviderError, "no se ejecuto fallback"):
            caller.call_model(
                [{"role": "user", "content": "hola"}],
                "local_cpp",
                stream_callback=chunks.append,
            )

        self.assertEqual(chunks, ["partial-cloud"])
        self.assertEqual(fallback.calls, 0)

    def test_manual_model_target_overrides_profile_model_exactly(self) -> None:
        class RecordingProvider(FakeOllamaProvider):
            seen_model = ""

            def generate(self, request: ModelRequest):
                self.seen_model = request.model
                return super().generate(request)

        registry = _registry(mode="manual", allow_runtime_switching=False)
        provider = RecordingProvider(alias="local_default", model="deepseek")
        providers = ProviderRegistry(
            model_registry=registry,
            providers={"local_default": provider},
        )
        client = MagicMock()
        client.list_models.return_value = ("deepseek",)
        settings = Settings()
        caller = ModelCaller(
            client=client,
            settings=settings,
            model_registry=registry,
            providers=providers,
            selection_policy=ModelSelectionPolicy(settings=settings, model_registry=registry, providers=providers),
            activity_logger=ActivityLogger(Path(tempfile.gettempdir()) / "nexo-model-manual-target.log"),
        )
        target = ModelTarget(
            target_id="ollama:qwen:latest",
            provider="ollama",
            model="qwen:latest",
            display_name="Ollama - qwen:latest",
            origin=ModelTargetOrigin.DISCOVERED,
            scope=ModelTargetScope.LOCAL,
            ready=True,
            capabilities=("chat",),
        )

        result = caller.call_model(
            [{"role": "user", "content": "hola"}],
            "local_default",
            model_target_binding=ModelTargetBinding(target, "local_default"),
        )

        self.assertEqual(provider.seen_model, "qwen:latest")
        self.assertEqual(result.model, "qwen:latest")
        self.assertEqual(result.selection_mode, "manual")

    def test_non_fallback_provider_error_never_switches_target(self) -> None:
        class RetentionFailureProvider(FakeLlamaCppProvider):
            def generate(self, request: ModelRequest):
                del request
                raise NonFallbackProviderError("retencion remota desconocida")

        registry = _registry(mode="manual", allow_runtime_switching=True)
        providers = ProviderRegistry(
            model_registry=registry,
            providers={
                "local_cpp": RetentionFailureProvider(alias="local_cpp", model="qwen.gguf"),
                "local_default": FakeOllamaProvider(alias="local_default", model="deepseek"),
            },
        )
        client = MagicMock()
        client.list_models.return_value = ("deepseek",)
        settings = Settings()
        caller = ModelCaller(
            client=client,
            settings=settings,
            model_registry=registry,
            providers=providers,
            selection_policy=ModelSelectionPolicy(
                settings=settings,
                model_registry=registry,
                providers=providers,
            ),
            activity_logger=ActivityLogger(Path(tempfile.gettempdir()) / "nexo-model-non-fallback.log"),
        )

        with self.assertRaisesRegex(NonFallbackProviderError, "retencion remota"):
            caller.call_model([{"role": "user", "content": "hola"}], "local_cpp")

    def test_blocked_provider_error_preserves_identity_and_never_switches_target(self) -> None:
        class HostileFallbackRead(ProviderError):
            def __getattribute__(self, name: str):
                if name == "fallback_blocked":
                    raise SystemExit("READ_SECRET")
                return super().__getattribute__(name)

        primary = HostileFallbackRead("cleanup remoto incompleto")
        block_provider_fallback_safely(primary)

        class CleanupFailureProvider(FakeLlamaCppProvider):
            def generate(self, request: ModelRequest):
                del request
                raise primary

        class CountingFallback(FakeOllamaProvider):
            calls = 0

            def generate(self, request: ModelRequest):
                self.calls += 1
                return super().generate(request)

        registry = _registry(mode="manual", allow_runtime_switching=True)
        fallback = CountingFallback(alias="local_default", model="deepseek")
        providers = ProviderRegistry(
            model_registry=registry,
            providers={
                "local_cpp": CleanupFailureProvider(alias="local_cpp", model="qwen.gguf"),
                "local_default": fallback,
            },
        )
        settings = Settings()
        client = MagicMock()
        client.list_models.return_value = ("deepseek",)
        caller = ModelCaller(
            client=client,
            settings=settings,
            model_registry=registry,
            providers=providers,
            selection_policy=ModelSelectionPolicy(settings=settings, model_registry=registry, providers=providers),
            activity_logger=ActivityLogger(Path(tempfile.gettempdir()) / "nexo-model-blocked-primary.log"),
        )

        with self.assertRaises(ProviderError) as raised:
            caller.call_model([{"role": "user", "content": "hola"}], "local_cpp")

        self.assertIs(raised.exception, primary)
        self.assertEqual(fallback.calls, 0)

    def test_exception_note_compatibility_never_replaces_primary(self) -> None:
        class MissingNoteProviderError(ProviderError):
            add_note = None

        class HostileNoteProviderError(ProviderError):
            def add_note(self, note: str) -> None:
                del note
                raise SystemExit("NOTE_SECRET")

        class HostileLookupProviderError(ProviderError):
            def __getattribute__(self, name: str):
                if name == "add_note":
                    raise KeyboardInterrupt("LOOKUP_SECRET")
                return super().__getattribute__(name)

        missing = MissingNoteProviderError("primary-missing")
        hostile = HostileNoteProviderError("primary-hostile")
        lookup = HostileLookupProviderError("primary-lookup")

        add_exception_note_safely(missing, "diagnostico")
        add_exception_note_safely(hostile, "diagnostico")
        add_exception_note_safely(lookup, "diagnostico")

        self.assertEqual(str(missing), "primary-missing")
        self.assertEqual(str(hostile), "primary-hostile")
        self.assertEqual(str(lookup), "primary-lookup")

    def test_manual_strict_does_not_fallback_automatically(self) -> None:
        caller = _caller(mode="manual", allow_runtime_switching=False, cpp_fail=True)

        with self.assertRaises(ChatClientError) as raised:
            caller.call_model(
                [{"role": "user", "content": "hola"}],
                "local_cpp",
                task_reason="analisis_estructural",
                reasoning_effort=ReasoningEffort.HIGH,
            )

        self.assertIn("modo manual", str(raised.exception))
        self.assertIn("No cambi", str(raised.exception))

    def test_manual_with_runtime_switching_uses_fallback(self) -> None:
        caller = _caller(mode="manual", allow_runtime_switching=True, cpp_fail=True)

        result = caller.call_model(
            [{"role": "user", "content": "hola"}],
            "local_cpp",
            task_reason="analisis_estructural",
            reasoning_effort=ReasoningEffort.HIGH,
        )

        self.assertEqual(result.used_alias, "local_default")
        self.assertTrue(result.fallback_used)
        self.assertEqual(result.selection_mode, "manual")
        self.assertIn("allow_runtime_switching=true", result.notice)

    def test_auto_mode_can_fallback_without_manual_override(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                "model_selection": {
                    "mode": "auto",
                    "default_backend": "local_default",
                    "allow_runtime_switching": True,
                    "fallback_order": ["local_default", "local_fast"],
                },
                "local_default": {"provider": "ollama", "model": "deepseek"},
                "local_fast": {"provider": "ollama", "model": "llama3.2"},
                "cloud_fallback": {"provider": "none", "model": ""},
            },
            fallback_model="llama3",
        )
        providers = ProviderRegistry(
            model_registry=registry,
            providers={
                "local_default": FakeOllamaProvider(alias="local_default", model="deepseek"),
                "local_fast": FakeOllamaProvider(
                    alias="local_fast", model="llama3.2", fail_generate=True, error="fast failed"
                ),
            },
        )
        client = MagicMock()
        client.list_models.return_value = ("deepseek", "llama3.2")
        caller = ModelCaller(
            client=client,
            settings=Settings(),
            model_registry=registry,
            providers=providers,
            selection_policy=ModelSelectionPolicy(
                settings=Settings(),
                model_registry=registry,
                providers=providers,
            ),
            activity_logger=ActivityLogger(Path(tempfile.gettempdir()) / "nexo-model-auto-fallback.log"),
        )

        result = caller.call_model(
            [{"role": "user", "content": "hola"}],
            "local_default",
            task_reason="consulta_general_corta",
            reasoning_effort=ReasoningEffort.LOW,
        )

        self.assertEqual(result.used_alias, "local_default")
        self.assertEqual(result.selection_mode, "auto")

    def test_benchmark_saves_metrics_without_real_backends(self) -> None:
        registry = _registry(mode="auto", allow_runtime_switching=True)
        providers = ProviderRegistry(
            model_registry=registry,
            providers={
                "local_default": FakeOllamaProvider(alias="local_default", model="deepseek"),
                "local_fast": FakeOllamaProvider(alias="local_fast", model="llama3.2"),
                "local_cpp": FakeLlamaCppProvider(alias="local_cpp", model="qwen.gguf"),
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "model_backends.json"
            payload = run_backend_benchmark(
                providers=providers,
                registry=registry,
                output_path=output,
            )

            self.assertTrue(output.exists())
            self.assertIn("aliases", payload)
            self.assertIn("local_cpp", payload["aliases"])


if __name__ == "__main__":
    unittest.main()
