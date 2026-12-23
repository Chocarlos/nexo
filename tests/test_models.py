from __future__ import annotations

import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from nexo.models import ModelProfile, ModelRegistry, is_cloud_egress_profile, is_ollama_cloud_model
from nexo.ollama_client import ChatClientError, OllamaClient, OpenAICompatibleClient


class ModelRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"models-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_load_parses_cloud_fallback_options(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "  max_context_tokens: 8192\n"
                "  reserved_reasoning_tokens: 3000\n"
                "  max_output_tokens: 2000\n"
                "  prompt_profile: terse\n"
                "  prefer_cloud_for_tasks:\n"
                "    - consulta_larga\n"
                "cloud_fallback:\n"
                "  provider: openai_compatible\n"
                "  model: gpt-4.1-mini\n"
                "  base_url: https://api.openai.com/v1\n"
                "  api_key_env: OPENAI_API_KEY\n"
                "  supports_prompt_caching: true\n"
                "  prompt_cache_header: X-Prompt-Cache-Key\n"
            ),
            encoding="utf-8",
        )

        registry = ModelRegistry.load(config_file, "llama3")

        self.assertEqual(registry.cloud_fallback.provider, "openai_compatible")
        self.assertEqual(registry.cloud_fallback.model, "gpt-4.1-mini")
        self.assertEqual(registry.cloud_fallback.base_url, "https://api.openai.com/v1")
        self.assertEqual(registry.cloud_fallback.api_key_env, "OPENAI_API_KEY")
        self.assertEqual(registry.local_default.max_context_tokens, 8192)
        self.assertEqual(registry.local_default.reserved_reasoning_tokens, 3000)
        self.assertEqual(registry.local_default.max_output_tokens, 2000)
        self.assertEqual(registry.local_default.prompt_profile, "terse")
        self.assertEqual(registry.local_default.prefer_cloud_for_tasks, ("consulta_larga",))
        self.assertTrue(registry.cloud_fallback.supports_prompt_caching)
        self.assertEqual(registry.cloud_fallback.prompt_cache_header, "X-Prompt-Cache-Key")

    def test_model_profile_provider_none_is_not_configured(self) -> None:
        profile = ModelProfile(provider="none", model="")

        self.assertFalse(profile.is_configured())

    def test_fallback_parser_supports_multiline_and_inline_lists(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "  prefer_cloud_for_tasks:\n"
                "    - consulta_larga\n"
                "    - analisis_estructural\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3.2\n"
                "cloud_fallback:\n"
                "  provider: none\n"
                '  model: ""\n'
                "  max_context_tokens: 128000\n"
                "  prefer_cloud_for_tasks: [consulta_larga, analisis_estructural]\n"
            ),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            registry = ModelRegistry.load(config_file, "fallback-model")

        self.assertEqual(
            registry.local_default.prefer_cloud_for_tasks,
            ("consulta_larga", "analisis_estructural"),
        )
        self.assertEqual(
            registry.cloud_fallback.prefer_cloud_for_tasks,
            ("consulta_larga", "analisis_estructural"),
        )
        self.assertEqual(registry.cloud_fallback.max_context_tokens, 128000)
        self.assertEqual(registry.cloud_fallback.provider, "none")
        self.assertFalse(registry.cloud_fallback.is_configured())

    def test_fallback_parser_raises_for_unsupported_critical_models_yaml(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_default:\n  provider: ollama\n  model: llama3\n  nested:\n    inner:\n      value: nope\n"),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            with self.assertRaisesRegex(RuntimeError, "PyYAML is required for models.yaml"):
                ModelRegistry.load(config_file, "fallback-model")

    def test_fallback_parser_supports_quoted_scalars(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_default:\n  provider: 'ollama'\n  model: \"llama3\"\n  prompt_profile: 'structured'\n"),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            registry = ModelRegistry.load(config_file, "fallback-model")

        self.assertEqual(registry.local_default.provider, "ollama")
        self.assertEqual(registry.local_default.model, "llama3")
        self.assertEqual(registry.local_default.prompt_profile, "structured")

    def test_load_fails_fast_for_unknown_profile_fields(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_default:\n  provider: ollama\n  model: llama3\n  max_ctx: 8192\n"),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "campo\\(s\\) desconocidos"):
            ModelRegistry.load(config_file, "fallback-model")

    def test_load_explains_editor_clients_are_not_model_providers(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_default:\n  provider: cursor\n  model: opus\n"),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "cliente MCP/editor"):
            ModelRegistry.load(config_file, "fallback-model")

    def test_load_fails_fast_when_models_yaml_is_not_mapping(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text("- not-a-profile\n", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "mapping top-level"):
            ModelRegistry.load(config_file, "fallback-model")

    def test_load_accepts_model_id_alias(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_default:\n  provider: ollama\n  model_id: llama3\n  max_context_tokens: 8192\n"),
            encoding="utf-8",
        )

        registry = ModelRegistry.load(config_file, "fallback-model")

        self.assertEqual(registry.local_default.model, "llama3")

    def test_openai_compatible_local_providers_are_local_and_default_urls(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: lmstudio\n"
                "  model: qwen-coder\n"
                "local_fast:\n"
                "  provider: jan\n"
                "  model: tiny\n"
                "cloud_fallback:\n"
                "  provider: openai_compatible_cloud\n"
                "  model: gpt\n"
                "  base_url: https://api.openai.com/v1\n"
                "  api_key_env: OPENAI_API_KEY\n"
            ),
            encoding="utf-8",
        )

        registry = ModelRegistry.load(config_file, "fallback")

        self.assertEqual(registry.local_default.base_url, "http://127.0.0.1:1234/v1")
        self.assertEqual(registry.local_fast.base_url, "http://127.0.0.1:1337/v1")
        self.assertEqual(registry.local_default.to_dict()["provider_scope"], "local")
        self.assertEqual(registry.cloud_fallback.to_dict()["provider_scope"], "cloud")
        self.assertTrue(registry.local_default.runtime_ready())

    def test_openai_compatible_local_rejects_public_base_url(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: openai_compatible_local\n"
                "  model: qwen-coder\n"
                "  base_url: https://example.com/v1\n"
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "local/loopback"):
            ModelRegistry.load(config_file, "fallback")

    def test_openai_compatible_local_rejects_private_ip_base_url(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: openai_compatible_local\n"
                "  model: qwen-coder\n"
                "  base_url: http://10.0.0.2:8080/v1\n"
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "local/loopback"):
            ModelRegistry.load(config_file, "fallback")

    def test_openai_compatible_local_rejects_private_prefix_hostname(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: openai_compatible_local\n"
                "  model: qwen-coder\n"
                "  base_url: https://10.attacker.example/v1\n"
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "local/loopback"):
            ModelRegistry.load(config_file, "fallback")

    def test_llamacpp_rejects_public_base_url(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_cpp:\n  provider: llamacpp\n  model: qwen-coder\n  base_url: https://example.com\n"),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "local/loopback"):
            ModelRegistry.load(config_file, "fallback")

    def test_llamacpp_runtime_ready_requires_loopback(self) -> None:
        remote = ModelProfile(provider="llamacpp", model="qwen", base_url="http://10.0.0.2:8080")
        local = ModelProfile(provider="llamacpp", model="qwen", base_url="http://127.0.0.1:8080")

        self.assertFalse(remote.runtime_ready())
        self.assertIn("local/loopback", remote.runtime_blocker())
        self.assertTrue(local.runtime_ready())

    def test_egress_policy_accounts_for_all_cloud_profiles(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: openai_compatible\n"
                "  model: gpt-4.1-mini\n"
                "  base_url: https://api.openai.com/v1\n"
                "  api_key_env: OPENAI_API_KEY\n"
                "local_fast:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "cloud_fallback:\n"
                "  provider: none\n"
                '  model: ""\n'
            ),
            encoding="utf-8",
        )

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            registry = ModelRegistry.load(config_file, "fallback")
            policy = registry.egress_policy(allow_cloud_fallback=True, ask_before_cloud=False)

        self.assertIn("local_default", policy["configured_cloud_profiles"])
        self.assertIn("local_default", policy["runtime_ready_cloud_profiles"])
        self.assertFalse(policy["local_only_now"])

    def test_ollama_cloud_model_is_reported_as_cloud_egress(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="gemma4:31b-cloud"),
            local_fast=ModelProfile(provider="ollama", model="llama3"),
            cloud_fallback=ModelProfile(provider="none", model=""),
        )

        policy = registry.egress_policy(allow_cloud_fallback=True, ask_before_cloud=True)

        self.assertTrue(is_ollama_cloud_model("gemma4:31b-cloud"))
        self.assertTrue(is_cloud_egress_profile(registry.local_default))
        self.assertEqual(registry.local_default.to_dict()["provider_scope"], "cloud")
        self.assertIn("local_default", policy["configured_cloud_profiles"])
        self.assertTrue(policy["cloud_requires_approval"])
        self.assertTrue(policy["local_only_now"])


class ChatClientTests(unittest.TestCase):
    def test_ollama_client_returns_message_content(self) -> None:
        client = OllamaClient(base_url="http://localhost:11434", model="llama3", timeout_seconds=5)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"message": {"content": "hola mundo"}}

        with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
            content = client.chat([{"role": "user", "content": "hola"}])

        self.assertEqual(content, "hola mundo")
        self.assertIn("/api/chat", mocked_post.call_args.args[0])

    def test_openai_compatible_client_requires_api_key(self) -> None:
        client = OpenAICompatibleClient(
            base_url="https://api.openai.com/v1",
            api_key_env="MISSING_OPENAI_KEY",
            timeout_seconds=5,
        )

        with self.assertRaises(ChatClientError):
            client.chat([{"role": "user", "content": "hola"}], model="gpt-4.1-mini")

    def test_openai_compatible_client_reads_chat_completion_response(self) -> None:
        client = OpenAICompatibleClient(
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            timeout_seconds=5,
        )
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "respuesta cloud",
                    }
                }
            ]
        }

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=False):
            with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
                content = client.chat([{"role": "user", "content": "hola"}], model="gpt-4.1-mini")

        self.assertEqual(content, "respuesta cloud")
        self.assertIn("/chat/completions", mocked_post.call_args.args[0])

    def test_openai_compatible_local_client_does_not_require_api_key(self) -> None:
        client = OpenAICompatibleClient(
            base_url="http://127.0.0.1:1234/v1",
            timeout_seconds=5,
            require_api_key=False,
        )
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "local ok"}}]}

        with patch("nexo.ollama_client.requests.post", return_value=response) as mocked_post:
            content = client.chat([{"role": "user", "content": "hola"}], model="qwen")

        self.assertEqual(content, "local ok")
        self.assertNotIn("Authorization", mocked_post.call_args.kwargs["headers"])

    def test_cloud_profile_runtime_ready_requires_api_key(self) -> None:
        from nexo.models import ModelProfile

        profile = ModelProfile(
            provider="openai_compatible",
            model="gpt-4.1-mini",
            base_url="https://api.openai.com/v1",
            api_key_env="NEXO_TEST_MISSING_KEY_XYZ",
        )
        self.assertFalse(profile.runtime_ready())
        self.assertIn("NEXO_TEST_MISSING_KEY_XYZ", profile.runtime_blocker())

    def test_cloud_profile_runtime_ready_when_key_present(self) -> None:
        from nexo.models import ModelProfile

        profile = ModelProfile(
            provider="openai_compatible",
            model="gpt-4.1-mini",
            base_url="https://api.openai.com/v1",
            api_key_env="NEXO_TEST_KEY_PRESENT",
        )
        with patch.dict(os.environ, {"NEXO_TEST_KEY_PRESENT": "sk-test"}, clear=False):
            self.assertTrue(profile.runtime_ready())
            self.assertEqual(profile.runtime_blocker(), "")

    def test_ollama_profile_runtime_ready_always_true(self) -> None:
        from nexo.models import ModelProfile

        profile = ModelProfile(provider="ollama", model="llama3")
        self.assertTrue(profile.runtime_ready())
        self.assertEqual(profile.runtime_blocker(), "")


class NamedCloudProviderTests(unittest.TestCase):
    """Ola A1 (T-INTEGRACION-ARNES): providers cloud con nombre nativo."""

    def test_all_named_providers_allowed_compatible_and_cloud(self) -> None:
        from nexo.models import (
            ALLOWED_PROVIDERS,
            CLOUD_PROVIDERS,
            NAMED_CLOUD_PROVIDERS,
            OPENAI_COMPATIBLE_PROVIDERS,
            is_cloud_egress_provider,
        )

        for name in sorted(NAMED_CLOUD_PROVIDERS):
            self.assertIn(name, ALLOWED_PROVIDERS)
            self.assertIn(name, CLOUD_PROVIDERS)
            self.assertIn(name, OPENAI_COMPATIBLE_PROVIDERS)
            self.assertTrue(is_cloud_egress_provider(name))

    def test_named_provider_defaults_verified_urls(self) -> None:
        from nexo.models import NAMED_CLOUD_DEFAULTS, _default_api_key_env, _default_base_url

        expected = {
            "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
            "moonshot": ("https://api.moonshot.ai/v1", "MOONSHOT_API_KEY"),
            "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
            "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY"),
            "minimax": ("https://api.minimax.io/v1", "MINIMAX_API_KEY"),
            "zai": ("https://api.z.ai/api/paas/v4", "ZAI_API_KEY"),
            "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
            "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
        }
        self.assertEqual(set(NAMED_CLOUD_DEFAULTS), set(expected))
        for name, (base_url, api_key_env) in expected.items():
            self.assertEqual(_default_base_url(name), base_url, name)
            self.assertEqual(_default_api_key_env(name), api_key_env, name)

    def test_named_provider_profile_loads_with_defaults(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        root = workspace_root / ".test_tmp" / f"models-named-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            config_file = root / "models.yaml"
            config_file.write_text("deepseek_fast:\n  provider: deepseek\n  model: deepseek-chat\n")
            registry = ModelRegistry.load(config_file, "fallback")
            profile = registry.resolve("deepseek_fast")
            self.assertEqual(profile.provider, "deepseek")
            self.assertEqual(profile.base_url, "https://api.deepseek.com")
            self.assertEqual(profile.api_key_env, "DEEPSEEK_API_KEY")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_named_provider_is_gated_cloud_egress(self) -> None:
        from nexo.models import cloud_egress_allowed, is_cloud_egress_provider

        self.assertTrue(is_cloud_egress_provider("zai", "glm-4.6"))
        # Politica por defecto: el egress queda bloqueado sin aprobacion.
        self.assertFalse(
            cloud_egress_allowed(privacy_mode="standard", allow_cloud_fallback=False, ask_before_cloud=True)
        )
        self.assertFalse(
            cloud_egress_allowed(privacy_mode="privacy_strict", allow_cloud_fallback=True, ask_before_cloud=False)
        )

    def test_mcp_client_names_still_rejected_with_dedicated_message(self) -> None:
        from nexo.models import MCP_CLIENT_NAMES, _provider_not_allowed_message

        for name in ("cursor", "antigravity", "opencode"):
            self.assertIn(name, MCP_CLIENT_NAMES)
            message = _provider_not_allowed_message(name)
            self.assertIn("cliente MCP/editor", message)
            self.assertNotIn("DeepSeek", message)
