from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.deep_analysis import DeepRepoAnalyzer
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager


class DeepAnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"deep-analysis-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo").mkdir(parents=True, exist_ok=True)
        (self.root / "nexo" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "nexo" / "router.py").write_text(
            "from nexo.memory import cache\n\ndef route():\n    return cache()\n",
            encoding="utf-8",
        )
        (self.root / "nexo" / "memory.py").write_text(
            "def cache():\n    return {}\n",
            encoding="utf-8",
        )
        (self.root / "tests").mkdir(parents=True, exist_ok=True)
        (self.root / "tests" / "test_router.py").write_text(
            "from nexo.router import route\n\ndef test_route():\n    assert route() == {}\n",
            encoding="utf-8",
        )
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=12000,
        )
        self.inventory.refresh()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_analyzer_writes_deep_analysis_artifact(self) -> None:
        artifact = DeepRepoAnalyzer(
            project_context=self.context,
            inventory=self.inventory,
        ).generate()

        self.assertTrue(artifact.exists())
        content = artifact.read_text(encoding="utf-8")
        self.assertIn("## Grafo de dependencias locales", content)
        self.assertIn("nexo/router.py -> nexo/memory.py", content)


if __name__ == "__main__":
    unittest.main()
