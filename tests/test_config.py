from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexo.config import DEFAULT_SYSTEM_PROMPT, RISK_SURFACE_THRESHOLD, Settings, _split_csv_env


class TestSplitCsvEnv(unittest.TestCase):
    def test_empty_env_returns_empty_tuple(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("_TEST_CSV_VAR", None)
            result = _split_csv_env("_TEST_CSV_VAR")
        self.assertEqual(result, ())

    def test_single_value(self) -> None:
        with patch.dict(os.environ, {"_TEST_CSV_VAR": "foo"}):
            result = _split_csv_env("_TEST_CSV_VAR")
        self.assertEqual(result, ("foo",))

    def test_multiple_values(self) -> None:
        with patch.dict(os.environ, {"_TEST_CSV_VAR": "foo,bar,baz"}):
            result = _split_csv_env("_TEST_CSV_VAR")
        self.assertEqual(result, ("foo", "bar", "baz"))

    def test_strips_whitespace_around_items(self) -> None:
        with patch.dict(os.environ, {"_TEST_CSV_VAR": "  foo , bar , baz  "}):
            result = _split_csv_env("_TEST_CSV_VAR")
        self.assertEqual(result, ("foo", "bar", "baz"))

    def test_ignores_empty_segments(self) -> None:
        with patch.dict(os.environ, {"_TEST_CSV_VAR": "foo,,bar,"}):
            result = _split_csv_env("_TEST_CSV_VAR")
        self.assertEqual(result, ("foo", "bar"))

    def test_returns_tuple_not_list(self) -> None:
        with patch.dict(os.environ, {"_TEST_CSV_VAR": "a,b"}):
            result = _split_csv_env("_TEST_CSV_VAR")
        self.assertIsInstance(result, tuple)


class TestSettingsDefaults(unittest.TestCase):
    def _clean_env(self) -> dict[str, str]:
        keys = [
            "CHATBOT_WORKSPACE",
            "CHATBOT_DATA_DIR",
            "CHATBOT_MODELS_FILE",
            "OLLAMA_BASE_URL",
            "OLLAMA_MODEL",
            "MAX_HISTORY_MESSAGES",
            "SUMMARY_MAX_CHARS",
            "MAX_FILE_READ_CHARS",
            "MAX_COMMAND_OUTPUT_CHARS",
            "MAX_INDEX_FILE_CHARS",
            "MAX_CONTEXT_CHUNKS",
            "MAX_CONTEXT_CHARS",
            "MAX_CONTEXT_TOKENS",
            "MAX_TOTAL_PROMPT_TOKENS",
            "EMBEDDINGS_ENABLED",
            "EMBEDDING_MODEL_NAME",
            "MAX_EMBEDDING_CHARS",
            "MAX_SCAN_DEPTH",
            "MAX_SELF_REVISION_ATTEMPTS",
            "REFLECTION_INTERVAL_TURNS",
            "DREAM_INTERVAL_TURNS",
            "DREAM_INTERVAL_SECONDS",
            "DREAM_MIN_TURNS_BEFORE_IDLE",
            "BOT_NAME",
            "SYSTEM_PROMPT",
            "OLLAMA_TIMEOUT_SECONDS",
            "COMMAND_TIMEOUT_SECONDS",
            "DEEP_ANALYSIS_TIMEOUT_SECONDS",
            "CHATBOT_COMMAND_PLUGINS",
        ]
        return {k: os.environ[k] for k in keys if k in os.environ}

    def test_default_ollama_base_url(self) -> None:
        saved = self._clean_env()
        for key in saved:
            os.environ.pop(key, None)
        try:
            settings = Settings()
            self.assertEqual(settings.ollama_base_url, "http://localhost:11434")
        finally:
            os.environ.update(saved)

    def test_default_ollama_model(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OLLAMA_MODEL", None)
            settings = Settings()
        self.assertEqual(settings.ollama_model, "llama3")

    def test_default_bot_name(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BOT_NAME", None)
            settings = Settings()
        self.assertEqual(settings.bot_name, "Nexo")

    def test_default_max_history_messages(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAX_HISTORY_MESSAGES", None)
            settings = Settings()
        self.assertEqual(settings.max_history_messages, 10)

    def test_default_embeddings_enabled_true(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EMBEDDINGS_ENABLED", None)
            settings = Settings()
        self.assertTrue(settings.embeddings_enabled)

    def test_embeddings_disabled_by_env(self) -> None:
        with patch.dict(os.environ, {"EMBEDDINGS_ENABLED": "0"}):
            settings = Settings()
        self.assertFalse(settings.embeddings_enabled)

    def test_embeddings_enabled_non_zero_value(self) -> None:
        with patch.dict(os.environ, {"EMBEDDINGS_ENABLED": "1"}):
            settings = Settings()
        self.assertTrue(settings.embeddings_enabled)

    def test_default_data_dir_name(self) -> None:
        # F2.10: instalacion nueva -> .nexo_data; workspace con .chatbot_data -> se
        # sigue usando y no se crea .nexo_data; NEXO_DATA_DIR gana sobre CHATBOT_DATA_DIR.
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHATBOT_DATA_DIR", None)
            os.environ.pop("NEXO_DATA_DIR", None)
            workspace = Path(tmp)
            self.assertEqual(Settings(workspace_path=workspace).data_dir_name, ".nexo_data")
            (workspace / ".chatbot_data").mkdir()
            self.assertEqual(Settings(workspace_path=workspace).data_dir_name, ".chatbot_data")
            self.assertFalse((workspace / ".nexo_data").exists())
            os.environ["CHATBOT_DATA_DIR"] = ".viejo"
            self.assertEqual(Settings(workspace_path=workspace).data_dir_name, ".viejo")
            os.environ["NEXO_DATA_DIR"] = ".nuevo"
            self.assertEqual(Settings(workspace_path=workspace).data_dir_name, ".nuevo")

    def test_legacy_chatbot_env_vars_are_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=False):
            for name in ("NEXO_WORKSPACE", "CHATBOT_WORKSPACE", "NEXO_COMMAND_PLUGINS", "CHATBOT_COMMAND_PLUGINS"):
                os.environ.pop(name, None)
            os.environ["CHATBOT_WORKSPACE"] = tmp
            os.environ["CHATBOT_COMMAND_PLUGINS"] = "viejo.mod"
            self.assertEqual(Settings().workspace_path, Path(tmp))
            self.assertEqual(Settings().command_plugin_specs, ("viejo.mod",))
            os.environ["NEXO_COMMAND_PLUGINS"] = "nuevo.mod"
            self.assertEqual(Settings().command_plugin_specs, ("nuevo.mod",))

    def test_project_context_adopts_legacy_dir_at_discovered_root(self) -> None:
        from nexo.project_context import ProjectContextManager

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHATBOT_DATA_DIR", None)
            os.environ.pop("NEXO_DATA_DIR", None)
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (root / ".chatbot_data").mkdir()
            sub = root / "pkg"
            sub.mkdir()
            ctx = ProjectContextManager(sub, Settings(workspace_path=sub).data_dir_name)
            # resolve(): en los runners de Windows el tmp llega como nombre corto (RUNNER~1).
            self.assertEqual(ctx.profile.data_dir.parent.resolve(), (root / ".chatbot_data").resolve())
            self.assertFalse((root / ".nexo_data").exists())

    def test_default_request_timeout(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OLLAMA_TIMEOUT_SECONDS", None)
            settings = Settings()
        self.assertEqual(settings.request_timeout_seconds, 120)

    def test_invalid_numeric_env_values_fall_back_to_defaults(self) -> None:
        with patch.dict(os.environ, {"MAX_HISTORY_MESSAGES": "abc", "OLLAMA_TIMEOUT_SECONDS": "12.5"}):
            settings = Settings()
        self.assertEqual(settings.max_history_messages, 10)
        self.assertEqual(settings.request_timeout_seconds, 120)

    def test_default_command_timeout(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COMMAND_TIMEOUT_SECONDS", None)
            settings = Settings()
        self.assertEqual(settings.command_timeout_seconds, 20)

    def test_workspace_path_is_path_instance(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHATBOT_WORKSPACE", None)
            settings = Settings()
        self.assertIsInstance(settings.workspace_path, Path)

    def test_models_file_is_path_instance(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHATBOT_MODELS_FILE", None)
            settings = Settings()
        self.assertIsInstance(settings.models_file, Path)

    def test_custom_ollama_url_from_env(self) -> None:
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://myhost:11434"}):
            settings = Settings()
        self.assertEqual(settings.ollama_base_url, "http://myhost:11434")

    def test_custom_ollama_model_from_env(self) -> None:
        with patch.dict(os.environ, {"OLLAMA_MODEL": "mistral"}):
            settings = Settings()
        self.assertEqual(settings.ollama_model, "mistral")

    def test_custom_bot_name_from_env(self) -> None:
        with patch.dict(os.environ, {"BOT_NAME": "Turbo"}):
            settings = Settings()
        self.assertEqual(settings.bot_name, "Turbo")

    def test_custom_max_history_from_env(self) -> None:
        with patch.dict(os.environ, {"MAX_HISTORY_MESSAGES": "20"}):
            settings = Settings()
        self.assertEqual(settings.max_history_messages, 20)

    def test_settings_is_frozen(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OLLAMA_MODEL", None)
            settings = Settings()
        with self.assertRaises((AttributeError, TypeError)):
            settings.ollama_model = "cannot_change"  # type: ignore[misc]

    def test_command_plugin_specs_default_empty(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHATBOT_COMMAND_PLUGINS", None)
            settings = Settings()
        self.assertEqual(settings.command_plugin_specs, ())

    def test_command_plugin_specs_from_env(self) -> None:
        with patch.dict(os.environ, {"CHATBOT_COMMAND_PLUGINS": "plugin_a,plugin_b"}):
            settings = Settings()
        self.assertEqual(settings.command_plugin_specs, ("plugin_a", "plugin_b"))

    def test_workspace_plugins_disabled_by_default(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHATBOT_ENABLE_WORKSPACE_PLUGINS", None)
            settings = Settings()
        self.assertFalse(settings.command_workspace_plugins_enabled)

    def test_workspace_plugins_can_be_enabled_explicitly(self) -> None:
        with patch.dict(os.environ, {"CHATBOT_ENABLE_WORKSPACE_PLUGINS": "1"}):
            settings = Settings()
        self.assertTrue(settings.command_workspace_plugins_enabled)

    def test_system_prompt_default_contains_spanish(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SYSTEM_PROMPT", None)
            settings = Settings()
        self.assertEqual(settings.system_prompt, DEFAULT_SYSTEM_PROMPT)

    def test_custom_workspace_path_from_env(self) -> None:
        with patch.dict(os.environ, {"CHATBOT_WORKSPACE": "/tmp/myproject"}):
            settings = Settings()
        self.assertEqual(settings.workspace_path, Path("/tmp/myproject"))

    def test_default_max_scan_depth(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAX_SCAN_DEPTH", None)
            settings = Settings()
        self.assertEqual(settings.max_scan_depth, 8)

    def test_default_reflection_interval_turns(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("REFLECTION_INTERVAL_TURNS", None)
            settings = Settings()
        self.assertEqual(settings.reflection_interval_turns, 5)

    def test_default_dream_interval_turns(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DREAM_INTERVAL_TURNS", None)
            settings = Settings()
        self.assertEqual(settings.dream_interval_turns, 10)

    def test_default_deep_analysis_timeout(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DEEP_ANALYSIS_TIMEOUT_SECONDS", None)
            settings = Settings()
        self.assertEqual(settings.deep_analysis_timeout_seconds, 6)


class TestConfigConstants(unittest.TestCase):
    def test_default_system_prompt_is_string(self) -> None:
        self.assertIsInstance(DEFAULT_SYSTEM_PROMPT, str)

    def test_default_system_prompt_not_empty(self) -> None:
        self.assertTrue(DEFAULT_SYSTEM_PROMPT.strip())

    def test_risk_surface_threshold_is_float(self) -> None:
        self.assertIsInstance(RISK_SURFACE_THRESHOLD, float)

    def test_risk_surface_threshold_in_valid_range(self) -> None:
        self.assertGreater(RISK_SURFACE_THRESHOLD, 0.0)
        self.assertLessEqual(RISK_SURFACE_THRESHOLD, 1.0)


if __name__ == "__main__":
    unittest.main()
