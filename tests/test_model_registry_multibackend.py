from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nexo.config import Settings
from nexo.model_config_manager import ModelConfigManager
from nexo.models import ModelRegistry


class ModelRegistryMultibackendTests(unittest.TestCase):
    def test_registry_loads_selection_and_local_cpp_profile(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                "model_selection": {
                    "mode": "manual",
                    "default_backend": "local_cpp",
                    "allow_runtime_switching": True,
                    "fallback_order": ["local_cpp", "local_default", "cloud_fallback"],
                },
                "local_default": {"provider": "ollama", "model": "deepseek"},
                "local_fast": {"provider": "ollama", "model": "llama3.2"},
                "local_cpp": {
                    "provider": "llamacpp",
                    "model": "qwen.gguf",
                    "enabled": True,
                    "base_url": "http://127.0.0.1:8080",
                    "performance_profile": "balanced",
                    "advanced": {"temperature": 0.15, "threads": "auto"},
                },
                "cloud_fallback": {"provider": "none", "model": ""},
            },
            fallback_model="llama3",
        )

        self.assertEqual(registry.selection.mode, "manual")
        self.assertEqual(registry.selection.default_backend, "local_cpp")
        self.assertIn("local_cpp", registry.aliases())
        self.assertEqual(registry.resolve("local_cpp").provider, "llamacpp")
        self.assertEqual(registry.resolve("local_cpp").performance_profile, "balanced")
        self.assertEqual(registry.resolve("local_cpp").advanced["threads"], "auto")

    def test_legacy_models_yaml_still_loads(self) -> None:
        registry = ModelRegistry.from_payload(
            {
                "local_default": {"provider": "ollama", "model": "deepseek"},
                "local_fast": {"provider": "ollama", "model": "llama3.2"},
                "cloud_fallback": {"provider": "none", "model": ""},
            },
            fallback_model="llama3",
        )

        self.assertEqual(registry.selection.mode, "auto")
        self.assertEqual(registry.selection.default_backend, "local_default")
        self.assertEqual(registry.local_default.model, "deepseek")

    def test_user_models_override_wins_over_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / ".chatbot_data" / "project"
            data_dir.mkdir(parents=True, exist_ok=True)
            defaults = root / "models.yaml"
            defaults.write_text(
                (
                    "local_default:\n  provider: ollama\n  model: deepseek\n"
                    "local_fast:\n  provider: ollama\n  model: llama3.2\n"
                    "local_cpp:\n  provider: llamacpp\n  model: qwen.gguf\n  enabled: false\n"
                    "  base_url: http://127.0.0.1:8080\n"
                    "cloud_fallback:\n  provider: none\n  model: ''\n"
                ),
                encoding="utf-8",
            )
            (root / "user_models.yaml").write_text(
                (
                    "model_selection:\n  mode: manual\n  default_backend: local_cpp\n"
                    "local_cpp:\n  enabled: true\n  performance_profile: performance\n"
                ),
                encoding="utf-8",
            )
            manager = ModelConfigManager.from_settings(
                Settings(workspace_path=root, models_file=defaults),
                project_root=root,
                data_dir=data_dir,
            )

            registry = manager.load_registry()

        self.assertEqual(registry.selection.mode, "manual")
        self.assertEqual(registry.selection.default_backend, "local_cpp")
        self.assertTrue(registry.resolve("local_cpp").enabled)
        self.assertEqual(registry.resolve("local_cpp").performance_profile, "performance")

    def test_corrupt_user_models_does_not_break_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / ".chatbot_data" / "project"
            data_dir.mkdir(parents=True, exist_ok=True)
            defaults = root / "models.yaml"
            defaults.write_text(
                (
                    "local_default:\n  provider: ollama\n  model: deepseek\n"
                    "local_fast:\n  provider: ollama\n  model: llama3.2\n"
                    "cloud_fallback:\n  provider: none\n  model: ''\n"
                ),
                encoding="utf-8",
            )
            (root / "user_models.yaml").write_text(
                "local_cpp:\n  provider: llamacpp\n    broken-indent: true\n",
                encoding="utf-8",
            )
            manager = ModelConfigManager.from_settings(
                Settings(workspace_path=root, models_file=defaults),
                project_root=root,
                data_dir=data_dir,
            )

            registry = manager.load_registry()

        self.assertEqual(registry.local_default.model, "deepseek")
        self.assertTrue(any("user_models.yaml corrupto" in error for error in registry.load_errors))


if __name__ == "__main__":
    unittest.main()
