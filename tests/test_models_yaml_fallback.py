from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from nexo.models import ModelRegistry


class ModelsYamlFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"models-yaml-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_fallback_reads_inline_lists_quotes_and_inline_comments(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: 'ollama' # local\n"
                '  model: "llama3"\n'
                "  prefer_cloud_for_tasks: [consulta_larga, analisis_estructural]\n"
                "  prompt_profile: 'terse'\n"
                "cloud_fallback:\n"
                "  provider: none\n"
                "  model:\n"
            ),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            registry = ModelRegistry.load(config_file, "fallback")

        self.assertEqual(registry.local_default.provider, "ollama")
        self.assertEqual(registry.local_default.model, "llama3")
        self.assertEqual(
            registry.local_default.prefer_cloud_for_tasks,
            ("consulta_larga", "analisis_estructural"),
        )
        self.assertEqual(registry.local_default.prompt_profile, "terse")
        self.assertEqual(registry.cloud_fallback.provider, "none")

    def test_fallback_inline_list_preserves_commas_inside_quotes(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "  prefer_cloud_for_tasks: ['consulta,larga', \"analisis,estructural\"]\n"
            ),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            registry = ModelRegistry.load(config_file, "fallback")

        self.assertEqual(
            registry.local_default.prefer_cloud_for_tasks,
            ("consulta,larga", "analisis,estructural"),
        )

    def test_fallback_reads_multiline_lists(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            (
                "local_default:\n"
                "  provider: ollama\n"
                "  model: llama3\n"
                "  prefer_cloud_for_tasks:\n"
                "    - consulta_larga\n"
                "    - revision\n"
            ),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            registry = ModelRegistry.load(config_file, "fallback")

        self.assertEqual(registry.local_default.prefer_cloud_for_tasks, ("consulta_larga", "revision"))

    def test_fallback_unsupported_structure_requires_pyyaml_for_models_yaml(self) -> None:
        config_file = self.root / "models.yaml"
        config_file.write_text(
            ("local_default:\n  provider: ollama\n  advanced:\n    nested: true\n"),
            encoding="utf-8",
        )

        with patch("nexo.models.yaml", None):
            with self.assertRaisesRegex(RuntimeError, "PyYAML is required for models.yaml"):
                ModelRegistry.load(config_file, "llama3")


if __name__ == "__main__":
    unittest.main()
