from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from nexo.contracts import ReasoningEffort
from nexo.models import (
    ModelConfigValidator,
    ModelProfile,
    ModelRegistry,
    _parse_bool,
    _parse_int,
    _parse_prompt_profile,
    _parse_scalar,
    _parse_task_preferences,
    _split_inline_list,
    _strip_inline_comment,
    _validate_profile,
    _validate_profiles_payload,
)


class TestModelProfileIsConfigured(unittest.TestCase):
    def test_none_provider_not_configured(self) -> None:
        p = ModelProfile(provider="none", model="x")
        self.assertFalse(p.is_configured())

    def test_empty_provider_not_configured(self) -> None:
        p = ModelProfile(provider="", model="x")
        self.assertFalse(p.is_configured())

    def test_empty_model_not_configured(self) -> None:
        p = ModelProfile(provider="ollama", model="")
        self.assertFalse(p.is_configured())

    def test_configured(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3")
        self.assertTrue(p.is_configured())


class TestModelProfileRuntimeReady(unittest.TestCase):
    def test_not_configured_not_ready(self) -> None:
        p = ModelProfile(provider="none", model="")
        self.assertFalse(p.runtime_ready())

    def test_cloud_missing_base_url_not_ready(self) -> None:
        p = ModelProfile(provider="openai", model="gpt-4", api_key_env="OPENAI_KEY")
        self.assertFalse(p.runtime_ready())

    def test_cloud_missing_api_key_env_not_ready(self) -> None:
        p = ModelProfile(provider="openai", model="gpt-4", base_url="https://api.openai.com")
        self.assertFalse(p.runtime_ready())

    def test_cloud_missing_env_var_not_ready(self) -> None:
        p = ModelProfile(
            provider="openai", model="gpt-4", base_url="https://api.openai.com", api_key_env="NOTSET_KEY_XYZ"
        )
        os.environ.pop("NOTSET_KEY_XYZ", None)
        self.assertFalse(p.runtime_ready())

    def test_ollama_always_ready(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3")
        self.assertTrue(p.runtime_ready())


class TestModelProfileRuntimeBlocker(unittest.TestCase):
    def test_not_configured(self) -> None:
        p = ModelProfile(provider="none", model="")
        self.assertIn("desconfigurado", p.runtime_blocker())

    def test_missing_base_url(self) -> None:
        p = ModelProfile(provider="openai", model="gpt-4", api_key_env="KEY")
        self.assertIn("base_url", p.runtime_blocker())

    def test_missing_api_key_env(self) -> None:
        p = ModelProfile(provider="openai", model="gpt-4", base_url="https://api.openai.com")
        self.assertIn("api_key_env", p.runtime_blocker())

    def test_missing_env_var(self) -> None:
        p = ModelProfile(
            provider="openai", model="gpt-4", base_url="https://api.openai.com", api_key_env="NO_SUCH_KEY_ABC"
        )
        os.environ.pop("NO_SUCH_KEY_ABC", None)
        blocker = p.runtime_blocker()
        self.assertIn("NO_SUCH_KEY_ABC", blocker)

    def test_ollama_no_blocker(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3")
        self.assertEqual(p.runtime_blocker(), "")


class TestModelProfileReasoningBudget(unittest.TestCase):
    def test_with_max_context_tokens(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3", max_context_tokens=32000, reserved_reasoning_tokens=8000)
        budget = p.reasoning_budget_tokens(ReasoningEffort.HIGH)
        self.assertGreater(budget, 0)
        self.assertLessEqual(budget, 32000 // 3)


class TestModelRegistryLoad(unittest.TestCase):
    def test_missing_file_returns_default(self) -> None:
        registry = ModelRegistry.load(Path("/nonexistent/models.yaml"), "llama3")
        self.assertEqual(registry.local_default.model, "llama3")

    def test_load_valid_yaml(self) -> None:
        content = """
local_default:
  provider: ollama
  model: llama3
local_fast:
  provider: ollama
  model: llama3
cloud_fallback:
  provider: none
  model: ''
"""
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="w", delete=False, encoding="utf-8") as f:
            f.write(content)
            tmp_path = Path(f.name)
        try:
            registry = ModelRegistry.load(tmp_path, "llama3")
            self.assertEqual(registry.local_default.model, "llama3")
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_load_emits_diagnostics_warnings(self) -> None:
        content = """
local_default:
  provider: ollama
  model: llama3
local_fast:
  provider: ollama
  model: llama3
cloud_fallback:
  provider: openai
  model: gpt-4
"""
        with tempfile.NamedTemporaryFile(suffix=".yaml", mode="w", delete=False, encoding="utf-8") as f:
            f.write(content)
            tmp_path = Path(f.name)
        try:
            with self.assertLogs("nexo.models", level="WARNING") as cm:
                registry = ModelRegistry.load(tmp_path, "llama3")
            # cloud_fallback without api_key_env should trigger a warning
            self.assertTrue(any("api_key_env" in msg for msg in cm.output))
        finally:
            tmp_path.unlink(missing_ok=True)


class TestModelRegistryResolve(unittest.TestCase):
    def test_resolve_returns_profile(self) -> None:
        registry = ModelRegistry.default("llama3")
        profile = registry.resolve("local_default")
        self.assertEqual(profile.provider, "ollama")
        self.assertEqual(profile.model, "llama3")

    def test_diagnostics_returns_tuple(self) -> None:
        registry = ModelRegistry.default("llama3")
        diags = registry.diagnostics()
        self.assertIsInstance(diags, tuple)


class TestModelConfigIssueToDict(unittest.TestCase):
    def test_to_dict(self) -> None:
        from nexo.models import ModelConfigIssue

        issue = ModelConfigIssue(severity="warning", profile="local_default", field="model", message="needs a model")
        d = issue.to_dict()
        self.assertEqual(d["severity"], "warning")
        self.assertEqual(d["field"], "model")


class TestModelConfigValidator(unittest.TestCase):
    def test_invalid_provider_issue(self) -> None:
        p = ModelProfile(provider="unknown_provider", model="x")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p)
        self.assertTrue(any("provider" in i.field for i in issues))

    def test_no_model_for_non_none_provider(self) -> None:
        p = ModelProfile(provider="ollama", model="")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p)
        self.assertTrue(any("model" in i.field for i in issues))

    def test_negative_max_context_tokens(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3")
        p2 = ModelProfile(provider="ollama", model="llama3", max_context_tokens=-1)
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p2)
        self.assertTrue(any("max_context_tokens" in i.field for i in issues))

    def test_negative_reasoning_tokens(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3", reserved_reasoning_tokens=-1)
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p)
        self.assertTrue(any("reserved_reasoning" in i.field for i in issues))

    def test_negative_output_tokens(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3", max_output_tokens=-1)
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p)
        self.assertTrue(any("max_output_tokens" in i.field for i in issues))

    def test_invalid_prompt_profile(self) -> None:
        p = ModelProfile(provider="ollama", model="llama3", prompt_profile="verbose")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("local_default", p)
        self.assertTrue(any("prompt_profile" in i.field for i in issues))

    def test_cloud_missing_api_key_env(self) -> None:
        p = ModelProfile(provider="openai", model="gpt-4", base_url="http://api.openai.com")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("cloud_fallback", p)
        self.assertTrue(any("api_key_env" in i.field for i in issues))

    def test_cloud_missing_base_url(self) -> None:
        p = ModelProfile(provider="openai", model="gpt-4", api_key_env="OPENAI_KEY")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("cloud_fallback", p)
        self.assertTrue(any("base_url" in i.field for i in issues))

    def test_incompatible_cloud_fallback_provider(self) -> None:
        p = ModelProfile(provider="local", model="llama3")
        validator = ModelConfigValidator()
        issues = validator.validate_profile("cloud_fallback", p)
        self.assertTrue(any("cloud_fallback" in i.field for i in issues))


class TestValidateProfilesPayload(unittest.TestCase):
    def test_non_dict_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profiles_payload("not a dict")

    def test_profile_not_dict_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profiles_payload({"local_default": "not_a_dict"})


class TestValidateProfile(unittest.TestCase):
    def test_not_dict_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", "string")

    def test_unknown_field_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", {"provider": "ollama", "model": "llama3", "unknown_field": "x"})

    def test_empty_provider_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", {"provider": ""})

    def test_invalid_provider_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", {"provider": "not_a_provider", "model": "x"})

    def test_missing_model_for_non_none_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", {"provider": "ollama", "model": ""})

    def test_model_and_model_id_conflict_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", {"provider": "ollama", "model": "llama3", "model_id": "different"})

    def test_invalid_token_count_raises(self) -> None:
        with self.assertRaises(ValueError):
            _validate_profile("local_default", {"provider": "ollama", "model": "llama3", "max_context_tokens": -1})


class TestParseScalar(unittest.TestCase):
    def test_empty_returns_empty_string(self) -> None:
        self.assertEqual(_parse_scalar(""), "")

    def test_inline_mapping_raises(self) -> None:
        with self.assertRaises(ValueError):
            _parse_scalar("{key: val}")

    def test_empty_inline_list(self) -> None:
        result = _parse_scalar("[]")
        self.assertEqual(result, [])

    def test_inline_list(self) -> None:
        result = _parse_scalar("[a, b]")
        self.assertEqual(result, ["a", "b"])

    def test_incomplete_inline_list_raises(self) -> None:
        with self.assertRaises(ValueError):
            _parse_scalar("[a, b")

    def test_quoted_value(self) -> None:
        self.assertEqual(_parse_scalar('"hello world"'), "hello world")
        self.assertEqual(_parse_scalar("'hello world'"), "hello world")

    def test_bool_true(self) -> None:
        self.assertEqual(_parse_scalar("true"), True)
        self.assertEqual(_parse_scalar("false"), False)

    def test_plain_string(self) -> None:
        self.assertEqual(_parse_scalar("llama3"), "llama3")


class TestSplitInlineList(unittest.TestCase):
    def test_simple_split(self) -> None:
        self.assertEqual(_split_inline_list("a, b, c"), ["a", " b", " c"])

    def test_unclosed_quotes_raises(self) -> None:
        with self.assertRaises(ValueError):
            _split_inline_list('"unclosed')

    def test_escaped_in_quotes(self) -> None:
        result = _split_inline_list('"a\\"b", c')
        self.assertEqual(len(result), 2)


class TestStripInlineComment(unittest.TestCase):
    def test_strips_hash_comment(self) -> None:
        result = _strip_inline_comment("key: value # comment")
        self.assertEqual(result, "key: value")

    def test_hash_in_string_not_stripped(self) -> None:
        result = _strip_inline_comment("key: 'value # not comment'")
        self.assertEqual(result, "key: 'value # not comment'")

    def test_no_comment(self) -> None:
        result = _strip_inline_comment("key: value")
        self.assertEqual(result, "key: value")


class TestParseInt(unittest.TestCase):
    def test_none_returns_default(self) -> None:
        self.assertEqual(_parse_int(None, default=0), 0)

    def test_empty_returns_default(self) -> None:
        self.assertEqual(_parse_int("", default=5), 5)

    def test_invalid_returns_default(self) -> None:
        self.assertEqual(_parse_int("invalid", default=3), 3)

    def test_valid_int(self) -> None:
        self.assertEqual(_parse_int(42, default=0), 42)
        self.assertEqual(_parse_int("100", default=0), 100)


class TestParseTaskPreferences(unittest.TestCase):
    def test_none_returns_empty(self) -> None:
        self.assertEqual(_parse_task_preferences(None), ())

    def test_string_splits(self) -> None:
        result = _parse_task_preferences("task_a, task_b")
        self.assertIn("task_a", result)

    def test_list_returns_tuple(self) -> None:
        result = _parse_task_preferences(["task_a", "task_b"])
        self.assertEqual(result, ("task_a", "task_b"))

    def test_other_type_returns_empty(self) -> None:
        self.assertEqual(_parse_task_preferences(42), ())


class TestParseBool(unittest.TestCase):
    def test_none_returns_default(self) -> None:
        self.assertFalse(_parse_bool(None, default=False))
        self.assertTrue(_parse_bool(None, default=True))

    def test_bool_passthrough(self) -> None:
        self.assertTrue(_parse_bool(True, default=False))
        self.assertFalse(_parse_bool(False, default=True))

    def test_truthy_strings(self) -> None:
        for val in ("true", "1", "yes", "si", "on"):
            self.assertTrue(_parse_bool(val, default=False))


class TestParsePromptProfile(unittest.TestCase):
    def test_valid_profiles(self) -> None:
        for profile in ("terse", "standard", "structured"):
            self.assertEqual(_parse_prompt_profile(profile), profile)

    def test_invalid_returns_standard(self) -> None:
        self.assertEqual(_parse_prompt_profile("verbose"), "standard")
        self.assertEqual(_parse_prompt_profile(None), "standard")


if __name__ == "__main__":
    unittest.main()
