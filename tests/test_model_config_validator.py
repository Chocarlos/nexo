from __future__ import annotations

import unittest

from nexo.models import ModelConfigValidator, ModelProfile, ModelRegistry


class ModelConfigValidatorTests(unittest.TestCase):
    def test_valid_registry_has_no_diagnostics(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(
                provider="ollama",
                model="llama3",
                max_context_tokens=8192,
                reserved_reasoning_tokens=1000,
                max_output_tokens=1000,
            ),
            local_fast=ModelProfile(provider="ollama", model="llama3.2"),
            cloud_fallback=ModelProfile(provider="none", model=""),
        )

        self.assertEqual(ModelConfigValidator().validate_registry(registry), ())

    def test_invalid_provider_and_token_budget_are_reported(self) -> None:
        issues = ModelConfigValidator().validate_profile(
            "local_default",
            ModelProfile(
                provider="mystery",
                model="",
                max_context_tokens=1000,
                reserved_reasoning_tokens=800,
                max_output_tokens=400,
            ),
        )

        fields = {issue.field for issue in issues}
        self.assertIn("provider", fields)
        self.assertIn("model", fields)
        self.assertIn("token_budget", fields)

    def test_editor_client_as_provider_reports_mcp_boundary(self) -> None:
        issues = ModelConfigValidator().validate_profile(
            "local_default",
            ModelProfile(provider="opencode", model="opus"),
        )

        provider_issue = next(issue for issue in issues if issue.field == "provider")
        self.assertIn("cliente MCP/editor", provider_issue.message)
        self.assertIn("nexo.editor_integrations", provider_issue.message)

    def test_cloud_provider_requires_api_key_env_and_base_url(self) -> None:
        issues = ModelConfigValidator().validate_profile(
            "cloud_fallback", ModelProfile(provider="openai", model="gpt-5")
        )

        fields = {issue.field for issue in issues}
        self.assertIn("api_key_env", fields)
        self.assertIn("base_url", fields)

    def test_ollama_cloud_model_reports_egress_warning(self) -> None:
        issues = ModelConfigValidator().validate_profile(
            "local_default", ModelProfile(provider="ollama", model="gemma4:31b-cloud")
        )

        model_issue = next(issue for issue in issues if issue.field == "model")
        self.assertIn("Ollama cloud", model_issue.message)
        self.assertIn("politica cloud", model_issue.message)

    def test_egress_policy_is_local_only_by_default(self) -> None:
        registry = ModelRegistry(
            local_default=ModelProfile(provider="ollama", model="llama3"),
            local_fast=ModelProfile(provider="ollama", model="llama3.2"),
            cloud_fallback=ModelProfile(
                provider="openai_compatible",
                model="gpt",
                base_url="https://api.openai.com/v1",
                api_key_env="NO_SUCH_KEY",
            ),
        )

        policy = registry.egress_policy()

        self.assertTrue(policy["local_only_now"])
        self.assertFalse(policy["cloud_fallback_allowed"])
        self.assertEqual(policy["cloud_fallback_provider_scope"], "cloud")


if __name__ == "__main__":
    unittest.main()
