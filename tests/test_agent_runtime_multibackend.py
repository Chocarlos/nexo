from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from nexo.config import Settings
from nexo.core import ChatbotEngine


class AgentRuntimeMultibackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="nexo-runtime-models-"))
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "models.yaml").write_text(
            (
                "model_selection:\n"
                "  mode: manual\n"
                "  default_backend: local_cpp\n"
                "  allow_runtime_switching: true\n"
                "local_default:\n  provider: ollama\n  model: deepseek\n"
                "local_fast:\n  provider: ollama\n  model: llama3.2\n"
                "local_cpp:\n"
                "  provider: llamacpp\n"
                "  model: qwen.gguf\n"
                "  enabled: true\n"
                "  base_url: http://127.0.0.1:8080\n"
                "  performance_profile: balanced\n"
                "cloud_fallback:\n  provider: none\n  model: ''\n"
            ),
            encoding="utf-8",
        )
        (self.root / "user_models.yaml").write_text(
            (
                "model_selection:\n"
                "  mode: manual\n"
                "  default_backend: local_cpp\n"
                "local_cpp:\n"
                "  enabled: true\n"
                "  performance_profile: performance\n"
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_engine_builds_multibackend_runtime_snapshot(self) -> None:
        engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root, models_file=self.root / "models.yaml"),
            self.root,
        )

        snapshot = engine.model_caller.runtime_snapshot(requested_alias="local_cpp")

        self.assertEqual(snapshot["selection"]["mode"], "manual")
        self.assertEqual(snapshot["selection"]["default_backend"], "local_cpp")
        self.assertEqual(snapshot["active"]["alias"], "local_cpp")
        self.assertEqual(snapshot["active"]["provider"], "llamacpp")

    def test_command_context_carries_multibackend_objects(self) -> None:
        engine = ChatbotEngine._create_for_project(
            Settings(workspace_path=self.root, models_file=self.root / "models.yaml"),
            self.root,
        )

        context = engine._build_command_context(0)

        self.assertIsNotNone(context.model_registry)
        self.assertIsNotNone(context.model_caller)
        self.assertIsNotNone(context.model_config_manager)
        self.assertIsNotNone(context.provider_registry)
        self.assertEqual(context.model_runtime["active"]["alias"], "local_cpp")


if __name__ == "__main__":
    unittest.main()
