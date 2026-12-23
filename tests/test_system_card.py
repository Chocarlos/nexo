from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nexo.learning import LearningProfile
from nexo.storage import JsonlStore
from nexo.system_card import SystemCardGenerator


def _make_profile(risk_scores: dict[str, float] | None = None) -> LearningProfile:
    profile = LearningProfile.empty()
    if risk_scores:
        object.__setattr__(profile, "module_risk_scores", risk_scores)
    return profile


class TestSystemCardGenerator(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)
        self.workflow_path = self.root / "workflow.jsonl"
        self.reflection_path = self.root / "reflections.jsonl"
        self.target = self.root / "system_card.md"
        self.workflow_store = JsonlStore(self.workflow_path)
        self.reflection_store = JsonlStore(self.reflection_path)
        self.generator = SystemCardGenerator()

    def _generate(self, profile: LearningProfile | None = None) -> str:
        path = self.generator.generate(
            workflow_store=self.workflow_store,
            reflection_store=self.reflection_store,
            learning_profile=profile or _make_profile(),
            project_name="TestProj",
            target_path=self.target,
        )
        return path.read_text(encoding="utf-8")

    def test_creates_target_file(self) -> None:
        self._generate()
        self.assertTrue(self.target.exists())

    def test_returns_target_path(self) -> None:
        path = self.generator.generate(
            workflow_store=self.workflow_store,
            reflection_store=self.reflection_store,
            learning_profile=_make_profile(),
            project_name="TestProj",
            target_path=self.target,
        )
        self.assertEqual(path, self.target)

    def test_includes_project_name_in_header(self) -> None:
        content = self._generate()
        self.assertIn("TestProj", content)

    def test_includes_kpi_section(self) -> None:
        content = self._generate()
        self.assertIn("KPIs", content)

    def test_includes_revision_rate(self) -> None:
        self.workflow_store.append({"validation_status": "REVISE"})
        self.workflow_store.append({"validation_status": "PASS"})
        content = self._generate()
        self.assertIn("Tasa de revisiones", content)

    def test_revision_rate_correct(self) -> None:
        for _ in range(2):
            self.workflow_store.append({"validation_status": "REVISE"})
        for _ in range(2):
            self.workflow_store.append({"validation_status": "PASS"})
        content = self._generate()
        self.assertIn("50.0%", content)

    def test_includes_rollback_rate(self) -> None:
        content = self._generate()
        self.assertIn("rollbacks", content.lower())

    def test_risky_modules_section_included(self) -> None:
        profile = _make_profile({"chatbot/core.py": 0.9, "chatbot/pipeline.py": 0.7})
        content = self._generate(profile=profile)
        self.assertIn("riesgo", content.lower())
        self.assertIn("core.py", content)

    def test_no_risky_modules_shows_placeholder(self) -> None:
        content = self._generate()
        self.assertIn("Sin riesgo historico", content)

    def test_reflection_optimization_shown(self) -> None:
        self.reflection_store.append({"optimization": "Aumentar chunks para mejorar retrieval."})
        content = self._generate()
        self.assertIn("Aumentar chunks", content)

    def test_empty_workflow_generates_valid_card(self) -> None:
        content = self._generate()
        self.assertIn("System Card", content)

    def test_benchmarks_section_present(self) -> None:
        content = self._generate()
        self.assertIn("Benchmarks", content)

    def test_benchmarks_from_file_shown(self) -> None:
        bench_dir = self.root / "benchmarks"
        bench_dir.mkdir()
        bench_file = bench_dir / "results.jsonl"
        bench_file.write_text(
            json.dumps({"benchmark_name": "smoke", "score": 8.5}) + "\n",
            encoding="utf-8",
        )
        content = self._generate()
        self.assertIn("smoke", content)
        self.assertIn("8.5", content)

    def test_no_benchmark_file_shows_placeholder(self) -> None:
        content = self._generate()
        self.assertIn("Sin benchmarks", content)

    def test_limitations_section_included(self) -> None:
        content = self._generate()
        self.assertIn("Limitaciones", content)


class TestLoadBenchmarkRows(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.generator = SystemCardGenerator()

    def test_missing_file_returns_empty(self) -> None:
        result = SystemCardGenerator._load_benchmark_rows(Path(self.tmp) / "nonexistent.jsonl")
        self.assertEqual(result, [])

    def test_valid_jsonl_loaded(self) -> None:
        path = Path(self.tmp) / "results.jsonl"
        path.write_text(
            json.dumps({"benchmark_name": "test1", "score": 7.0})
            + "\n"
            + json.dumps({"benchmark_name": "test2", "score": 9.0})
            + "\n",
            encoding="utf-8",
        )
        rows = SystemCardGenerator._load_benchmark_rows(path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["benchmark_name"], "test1")

    def test_invalid_json_lines_skipped(self) -> None:
        path = Path(self.tmp) / "mixed.jsonl"
        path.write_text(
            json.dumps({"score": 5.0}) + "\n" + "not json at all\n" + json.dumps({"score": 7.0}) + "\n",
            encoding="utf-8",
        )
        rows = SystemCardGenerator._load_benchmark_rows(path)
        self.assertEqual(len(rows), 2)

    def test_empty_lines_skipped(self) -> None:
        path = Path(self.tmp) / "sparse.jsonl"
        path.write_text(
            "\n" + json.dumps({"score": 3.0}) + "\n" + "\n",
            encoding="utf-8",
        )
        rows = SystemCardGenerator._load_benchmark_rows(path)
        self.assertEqual(len(rows), 1)

    def test_non_dict_json_lines_skipped(self) -> None:
        path = Path(self.tmp) / "lists.jsonl"
        path.write_text(
            "[1, 2, 3]\n" + json.dumps({"score": 6.0}) + "\n",
            encoding="utf-8",
        )
        rows = SystemCardGenerator._load_benchmark_rows(path)
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
