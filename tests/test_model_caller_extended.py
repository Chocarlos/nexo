from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from nexo.model_caller import ModelCaller, ModelCallResult
from nexo.ollama_client import ChatClientError, OllamaClientError


def _make_profile(
    provider: str = "ollama",
    model: str = "llama3",
    configured: bool = True,
    ready: bool = True,
    base_url: str = "http://localhost:11434",
    api_key_env: str = "",
    supports_caching: bool = False,
    cache_header: str = "",
) -> MagicMock:
    profile = MagicMock()
    profile.provider = provider
    profile.model = model
    profile.is_configured.return_value = configured
    profile.runtime_ready.return_value = ready
    profile.runtime_blocker.return_value = "missing_key"
    profile.base_url = base_url
    profile.api_key_env = api_key_env
    profile.supports_prompt_caching = supports_caching
    profile.prompt_cache_header = cache_header
    profile.output_budget_tokens.return_value = 0
    return profile


def _make_registry(
    local_default: MagicMock | None = None,
    local_fast: MagicMock | None = None,
    cloud_fallback: MagicMock | None = None,
) -> MagicMock:
    registry = MagicMock()
    registry.local_default = local_default or _make_profile()
    registry.local_fast = local_fast or _make_profile()
    registry.cloud_fallback = cloud_fallback or _make_profile(configured=False)
    registry.resolve.side_effect = lambda alias: {
        "local_default": registry.local_default,
        "local_fast": registry.local_fast,
        "cloud_fallback": registry.cloud_fallback,
    }.get(alias, _make_profile(configured=False))
    return registry


def _make_caller(
    client: MagicMock | None = None,
    registry: MagicMock | None = None,
    *,
    allow_cloud: bool = False,
) -> ModelCaller:
    if client is None:
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        client.chat.return_value = "response text"
    settings = MagicMock()
    client.base_url = "http://localhost:11434"
    client.for_endpoint.return_value = client
    settings.ollama_base_url = client.base_url
    settings.request_timeout_seconds = 120
    settings.model_privacy_mode = "local_first"
    settings.allow_cloud_fallback = allow_cloud
    settings.ask_before_cloud = True
    if registry is None:
        registry = _make_registry()
    logger = MagicMock()
    return ModelCaller(
        client=client,
        settings=settings,
        model_registry=registry,
        activity_logger=logger,
    )


class TestCallModelAllCandidatesExhausted(unittest.TestCase):
    def test_raises_when_all_fail(self) -> None:
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        client.chat.side_effect = OllamaClientError("timeout")
        registry = _make_registry(
            local_default=_make_profile(model="llama3"),
            cloud_fallback=_make_profile(configured=False),
        )
        caller = _make_caller(client=client, registry=registry)
        with self.assertRaises(ChatClientError) as ctx:
            caller.call_model([{"role": "user", "content": "hi"}], "local_default")
        self.assertIn("ningun provider", str(ctx.exception))

    def test_redacts_provider_errors_in_aggregated_failure(self) -> None:
        secret = "sk-modelcaller-1234567890abcdef"
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        client.chat.side_effect = ChatClientError(f"upstream leaked {secret}")
        registry = _make_registry(
            local_default=_make_profile(model="llama3"),
            cloud_fallback=_make_profile(configured=False),
        )
        caller = _make_caller(client=client, registry=registry)

        with self.assertRaises(ChatClientError) as ctx:
            caller.call_model([{"role": "user", "content": "hi"}], "local_default")

        rendered = str(ctx.exception)
        self.assertNotIn(secret, rendered)
        self.assertIn("[REDACTED", rendered)


class TestModelCandidatesPreferCloud(unittest.TestCase):
    def test_prefer_cloud_fallback_remaps_local_fast_to_local_default(self) -> None:
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        client.chat.return_value = "ok"
        local_default = _make_profile(model="llama3")
        local_fast = _make_profile(model="llama3-fast")
        cloud_fallback = _make_profile(configured=False)
        registry = _make_registry(
            local_default=local_default,
            local_fast=local_fast,
            cloud_fallback=cloud_fallback,
        )
        caller = _make_caller(client=client, registry=registry)
        result = caller.call_model(
            [{"role": "user", "content": "hi"}],
            "local_fast",
            prefer_cloud_fallback=True,
        )
        self.assertIsInstance(result, ModelCallResult)

    def test_duplicate_alias_skipped(self) -> None:
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        client.chat.return_value = "ok"
        profile = _make_profile(model="llama3")
        registry = _make_registry(
            local_default=profile,
            local_fast=profile,
        )
        caller = _make_caller(client=client, registry=registry)
        result = caller.call_model([{"role": "user", "content": "hi"}], "local_default")
        self.assertEqual(result.response, "ok")


class TestMissingModelCandidatesMessage(unittest.TestCase):
    def test_ollama_model_not_installed(self) -> None:
        client = MagicMock()
        client.has_model.return_value = False
        profile = _make_profile(provider="ollama", model="llama3")
        registry = _make_registry(local_default=profile, cloud_fallback=_make_profile(configured=False))
        caller = _make_caller(client=client, registry=registry)
        msg = caller.missing_model_candidates_message("local_default", prefer_cloud_fallback=False)
        self.assertIn("no esta instalado", msg)

    def test_ollama_client_error(self) -> None:
        client = MagicMock()
        client.has_model.side_effect = ChatClientError("connection failed")
        profile = _make_profile(provider="ollama", model="llama3")
        registry = _make_registry(local_default=profile, cloud_fallback=_make_profile(configured=False))
        caller = _make_caller(client=client, registry=registry)
        msg = caller.missing_model_candidates_message("local_default", prefer_cloud_fallback=False)
        self.assertIn("Ollama", msg)

    def test_not_configured(self) -> None:
        profile = _make_profile(configured=False)
        registry = _make_registry(local_default=profile)
        caller = _make_caller(registry=registry)
        msg = caller.missing_model_candidates_message("local_default", prefer_cloud_fallback=False)
        self.assertIn("no esta configurado", msg)

    def test_openai_not_ready(self) -> None:
        profile = _make_profile(provider="openai", model="gpt-4", ready=False)
        registry = _make_registry(local_default=profile)
        caller = _make_caller(registry=registry, allow_cloud=True)
        msg = caller.missing_model_candidates_message("local_default", prefer_cloud_fallback=False)
        self.assertIn("no esta listo", msg)

    def test_cloud_fallback_not_ready(self) -> None:
        profile = _make_profile(configured=False)
        cloud = _make_profile(provider="openai", model="gpt-4", ready=False)
        registry = _make_registry(local_default=profile, cloud_fallback=cloud)
        caller = _make_caller(registry=registry, allow_cloud=True)
        msg = caller.missing_model_candidates_message("local_default", prefer_cloud_fallback=False)
        self.assertIn("cloud_fallback no esta listo", msg)

    def test_cloud_fallback_not_configured_when_alias_is_cloud(self) -> None:
        cloud = _make_profile(configured=False)
        registry = _make_registry(cloud_fallback=cloud)
        registry.resolve.side_effect = lambda alias: cloud
        caller = _make_caller(registry=registry)
        msg = caller.missing_model_candidates_message("cloud_fallback", prefer_cloud_fallback=False)
        self.assertIn("cloud_fallback", msg)

    def test_available_local_models_warning_is_redacted(self) -> None:
        secret = "sk-listmodels-1234567890abcdef"
        client = MagicMock()
        client.list_models.side_effect = ChatClientError(f"failed {secret}")
        logger = MagicMock()
        caller = _make_caller(client=client)
        caller.activity_logger = logger

        result = caller._available_local_models()

        self.assertIsNone(result)
        warning = logger.warning.call_args.args[0]
        self.assertNotIn(secret, warning)
        self.assertIn("[REDACTED", warning)


class TestCallProfile(unittest.TestCase):
    def test_not_configured_raises(self) -> None:
        caller = _make_caller()
        profile = _make_profile(configured=False)
        with self.assertRaises(ChatClientError):
            caller.call_profile([], profile)

    def test_ollama_with_stream_callback(self) -> None:
        client = MagicMock()
        client.chat.return_value = "streamed response"
        caller = _make_caller(client=client)
        profile = _make_profile(provider="ollama", model="llama3")
        collected: list[str] = []
        result = caller.call_profile(
            [{"role": "user", "content": "hi"}],
            profile,
            stream_callback=collected.append,
        )
        self.assertEqual(result, "streamed response")
        client.chat.assert_called_once()
        call_kwargs = client.chat.call_args.kwargs
        self.assertEqual(call_kwargs["stream_callback"], collected.append)

    def test_openai_with_prompt_cache_header(self) -> None:
        caller = _make_caller()
        caller.settings.allow_cloud_fallback = True
        caller.settings.ask_before_cloud = False
        profile = _make_profile(
            provider="openai",
            model="gpt-4",
            api_key_env="OPENAI_KEY",
            supports_caching=True,
            cache_header="X-Cache-Tag",
        )
        mock_client = MagicMock()
        mock_client.chat.return_value = "cloud response"
        with patch("nexo.model_caller.OpenAICompatibleClient", return_value=mock_client):
            result = caller.call_profile(
                [{"role": "user", "content": "hi"}],
                profile,
                prompt_prefix_hash="abc123",
            )
        self.assertEqual(result, "cloud response")

    def test_anthropic_respects_local_first_gate(self) -> None:
        caller = _make_caller()
        profile = _make_profile(provider="anthropic", model="claude")
        with self.assertRaises(ChatClientError) as ctx:
            caller.call_profile([], profile)
        self.assertIn("Cloud bloqueado", str(ctx.exception))

    def test_unknown_provider_raises(self) -> None:
        caller = _make_caller()
        profile = _make_profile(provider="custom", model="model")
        with self.assertRaises(ChatClientError) as ctx:
            caller.call_profile([], profile)
        self.assertIn("no soportado", str(ctx.exception))


class TestFallbackReasonFromError(unittest.TestCase):
    def test_timeout_reason(self) -> None:
        exc = ChatClientError("timeout ocurrio")
        result = ModelCaller.fallback_reason_from_error(exc, "")
        self.assertIn("tiempo", result)

    def test_offline_reason(self) -> None:
        exc = ChatClientError("No se pudo conectar con Ollama activo")
        result = ModelCaller.fallback_reason_from_error(exc, "")
        self.assertIn("ollama", result.lower())

    def test_model_not_installed(self) -> None:
        exc = ChatClientError("el modelo local no esta instalado")
        result = ModelCaller.fallback_reason_from_error(exc, "")
        self.assertIn("instalado", result)

    def test_consulta_larga_reason(self) -> None:
        exc = ChatClientError("generic error")
        result = ModelCaller.fallback_reason_from_error(exc, "consulta_larga")
        self.assertIn("capaz", result)

    def test_default_reason(self) -> None:
        exc = ChatClientError("unknown error")
        result = ModelCaller.fallback_reason_from_error(exc, "other")
        self.assertIn("no pudo completar", result)


class TestCloudReasonForPreference(unittest.TestCase):
    def test_consulta_larga(self) -> None:
        result = ModelCaller.cloud_reason_for_preference("consulta_larga")
        self.assertIn("amplio", result)

    def test_revision(self) -> None:
        result = ModelCaller.cloud_reason_for_preference("revision:deep")
        self.assertIn("revision", result)

    def test_default(self) -> None:
        result = ModelCaller.cloud_reason_for_preference("other")
        self.assertIn("excede", result)


class TestLooksTruncatedResponse(unittest.TestCase):
    def test_empty_response(self) -> None:
        self.assertFalse(ModelCaller.looks_truncated_response(""))

    def test_unclosed_code_fence(self) -> None:
        self.assertTrue(ModelCaller.looks_truncated_response("Here is code:\n```python\nx = 1"))

    def test_truncated_marker(self) -> None:
        self.assertTrue(ModelCaller.looks_truncated_response("text [contenido truncado]"))

    def test_short_response_not_truncated(self) -> None:
        self.assertFalse(ModelCaller.looks_truncated_response("short response"))

    def test_long_response_ending_with_ellipsis(self) -> None:
        long = "x" * 600 + "..."
        self.assertTrue(ModelCaller.looks_truncated_response(long))

    def test_long_response_ending_with_comma(self) -> None:
        long = "x" * 600 + ","
        self.assertTrue(ModelCaller.looks_truncated_response(long))

    def test_long_clean_response(self) -> None:
        long = "x" * 600 + " end."
        self.assertFalse(ModelCaller.looks_truncated_response(long))


class TestAvailableLocalModels(unittest.TestCase):
    def test_returns_models(self) -> None:
        client = MagicMock()
        client.list_models.return_value = ("llama3",)
        caller = _make_caller(client=client)
        result = caller._available_local_models()
        self.assertEqual(result, ("llama3",))

    def test_exception_returns_none(self) -> None:
        client = MagicMock()
        client.list_models.side_effect = ChatClientError("offline")
        caller = _make_caller(client=client)
        result = caller._available_local_models()
        self.assertIsNone(result)

    def test_silent_mode_no_log(self) -> None:
        client = MagicMock()
        client.list_models.side_effect = ChatClientError("offline")
        caller = _make_caller(client=client)
        result = caller._available_local_models(silent=True)
        self.assertIsNone(result)
        caller.activity_logger.warning.assert_not_called()


class TestOllamaModelAvailable(unittest.TestCase):
    def test_empty_model_name(self) -> None:
        self.assertFalse(ModelCaller._ollama_model_available("", ("llama3",)))

    def test_none_available_returns_true(self) -> None:
        self.assertTrue(ModelCaller._ollama_model_available("llama3", None))

    def test_exact_match(self) -> None:
        self.assertTrue(ModelCaller._ollama_model_available("llama3", ("llama3",)))

    def test_latest_suffix_match(self) -> None:
        self.assertTrue(ModelCaller._ollama_model_available("llama3", ("llama3:latest",)))


class TestProfileStatus(unittest.TestCase):
    def test_ollama_missing(self) -> None:
        caller = _make_caller()
        profile = _make_profile(provider="ollama", model="missing_model")
        result = caller._profile_status("local_default", profile, ("llama3",))
        self.assertIn("[missing]", result)

    def test_openai_blocked(self) -> None:
        caller = _make_caller()
        profile = _make_profile(provider="openai", model="gpt-4", ready=False)
        result = caller._profile_status("cloud_fallback", profile, None)
        self.assertIn("bloqueado por politica local-first", result)


if __name__ == "__main__":
    unittest.main()
