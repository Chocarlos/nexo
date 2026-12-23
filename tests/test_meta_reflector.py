from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.inventory import ProjectInventory
from nexo.meta_reflector import MetaReflection, MetaReflector
from nexo.project_context import ProjectContextManager


class MetaReflectionSerializationTests(unittest.TestCase):
    def test_to_dict_roundtrip_preserves_all_fields(self) -> None:
        reflection = MetaReflection(
            generated_at="2026-01-01T00:00:00",
            pattern_lines=("linea uno", "linea dos"),
            module_risk_adjustments=(("chatbot/storage.py", 0.75),),
            intent_weight_overrides=(("debug", (("core", 0.15),)),),
            recommended_actions=("verificar storage",),
        )

        restored = MetaReflection.from_dict(reflection.to_dict())

        self.assertEqual(restored.generated_at, "2026-01-01T00:00:00")
        self.assertEqual(restored.pattern_lines, ("linea uno", "linea dos"))
        self.assertEqual(restored.module_risk_adjustments, (("chatbot/storage.py", 0.75),))
        self.assertEqual(restored.recommended_actions, ("verificar storage",))

    def test_from_dict_with_empty_payload_returns_defaults(self) -> None:
        reflection = MetaReflection.from_dict({"generated_at": "2026-01-01T10:00:00"})

        self.assertEqual(reflection.pattern_lines, ())
        self.assertEqual(reflection.module_risk_adjustments, ())
        self.assertEqual(reflection.recommended_actions, ())

    def test_from_dict_ignores_malformed_risk_entries(self) -> None:
        payload = {
            "generated_at": "2026-01-01T00:00:00",
            "module_risk_adjustments": [
                {"path": "chatbot/core.py", "score": 0.5},
                {"score": 0.9},
                None,
                "not_a_dict",
            ],
        }

        reflection = MetaReflection.from_dict(payload)

        self.assertEqual(len(reflection.module_risk_adjustments), 1)
        self.assertEqual(reflection.module_risk_adjustments[0][0], "chatbot/core.py")

    def test_summary_lines_is_alias_for_pattern_lines(self) -> None:
        reflection = MetaReflection(
            generated_at="2026-01-01T00:00:00",
            pattern_lines=("patron A",),
        )

        self.assertEqual(reflection.summary_lines, reflection.pattern_lines)


class MetaReflectorTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"meta-reflector-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot").mkdir(parents=True, exist_ok=True)
        (self.root / "chatbot" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "chatbot" / "storage.py").write_text("def load(): return {}\n", encoding="utf-8")
        self.context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.context,
            index_file=self.context.profile.index_file,
            max_file_chars=10000,
        )
        self.inventory.refresh()
        self.target_file = self.context.profile.meta_reflection_file
        self.reflector = MetaReflector(
            inventory=self.inventory,
            target_file=self.target_file,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_load_returns_none_when_file_missing(self) -> None:
        self.assertFalse(self.target_file.exists())
        self.assertIsNone(self.reflector.load())

    def test_load_returns_none_for_invalid_json(self) -> None:
        self.target_file.parent.mkdir(parents=True, exist_ok=True)
        self.target_file.write_text("not json {{", encoding="utf-8")

        self.assertIsNone(self.reflector.load())

    def test_persist_and_load_roundtrip(self) -> None:
        reflection = MetaReflection(
            generated_at="2026-05-12T10:00:00",
            pattern_lines=("meta-patron observado",),
        )

        self.reflector.persist(reflection)
        loaded = self.reflector.load()

        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.pattern_lines, ("meta-patron observado",))
        self.assertEqual(loaded.generated_at, "2026-05-12T10:00:00")

    def test_analyze_traces_empty_data_returns_empty_patterns(self) -> None:
        reflection = self.reflector.analyze_traces(
            workflow_rows=[],
            reflection_rows=[],
            memory_rows=[],
        )

        self.assertIsInstance(reflection, MetaReflection)
        self.assertEqual(reflection.pattern_lines, ())
        self.assertEqual(reflection.module_risk_adjustments, ())

    def test_analyze_traces_detects_repeated_plan_failures(self) -> None:
        rows = [
            {"blocked_reason": "planner timeout", "validation_issues": [], "workflow_nodes": []},
            {"blocked_reason": "planner json error", "validation_issues": [], "workflow_nodes": []},
            {"blocked_reason": "planner json error", "validation_issues": [], "workflow_nodes": []},
        ]

        reflection = self.reflector.analyze_traces(
            workflow_rows=rows,
            reflection_rows=[],
            memory_rows=[],
        )

        self.assertTrue(any("planner" in line.lower() for line in reflection.pattern_lines))

    def test_analyze_traces_detects_high_self_revision_rate(self) -> None:
        rows = [
            {"blocked_reason": "", "validation_issues": [], "workflow_nodes": ["call_model", "self_revision"]},
            {"blocked_reason": "", "validation_issues": [], "workflow_nodes": ["call_model", "self_revision"]},
            {"blocked_reason": "", "validation_issues": [], "workflow_nodes": ["call_model", "self_revision"]},
        ]

        reflection = self.reflector.analyze_traces(
            workflow_rows=rows,
            reflection_rows=[],
            memory_rows=[],
        )

        self.assertTrue(any("auto-revision" in line.lower() for line in reflection.pattern_lines))

    def test_analyze_traces_builds_module_risk_from_validation_issues(self) -> None:
        rows = [
            {"blocked_reason": "", "validation_issues": ["error en chatbot/storage.py"], "workflow_nodes": []},
            {"blocked_reason": "", "validation_issues": ["fallo en chatbot/storage.py"], "workflow_nodes": []},
            {"blocked_reason": "", "validation_issues": ["chatbot/storage.py sintaxis"], "workflow_nodes": []},
        ]

        reflection = self.reflector.analyze_traces(
            workflow_rows=rows,
            reflection_rows=[],
            memory_rows=[],
        )

        risk_paths = {path for path, _ in reflection.module_risk_adjustments}
        self.assertIn("chatbot/storage.py", risk_paths)

    def test_response_preview_does_not_poison_module_risk(self) -> None:
        # NEXO-AUDIT-020: el texto libre (response_preview) no debe inflar el riesgo
        # de un modulo; solo cuentan los campos estructurados (validation_issues).
        rows = [
            {
                "blocked_reason": "",
                "validation_issues": [],
                "response_preview": "revisa chatbot/storage.py",
                "workflow_nodes": [],
            },
            {
                "blocked_reason": "",
                "validation_issues": [],
                "response_preview": "otra vez chatbot/storage.py",
                "workflow_nodes": [],
            },
            {
                "blocked_reason": "",
                "validation_issues": [],
                "response_preview": "chatbot/storage.py de nuevo",
                "workflow_nodes": [],
            },
        ]

        reflection = self.reflector.analyze_traces(
            workflow_rows=rows,
            reflection_rows=[],
            memory_rows=[],
        )

        risk_paths = {path for path, _ in reflection.module_risk_adjustments}
        self.assertNotIn("chatbot/storage.py", risk_paths)

    def test_analyze_traces_recommended_actions_reference_risky_paths(self) -> None:
        rows = [
            {"blocked_reason": "", "validation_issues": ["chatbot/storage.py error"], "workflow_nodes": []},
            {"blocked_reason": "", "validation_issues": ["chatbot/storage.py fallo"], "workflow_nodes": []},
            {"blocked_reason": "", "validation_issues": ["chatbot/storage.py crash"], "workflow_nodes": []},
        ]

        reflection = self.reflector.analyze_traces(
            workflow_rows=rows,
            reflection_rows=[],
            memory_rows=[],
        )

        joined = " ".join(reflection.recommended_actions)
        self.assertIn("storage.py", joined)

    def test_persist_writes_valid_json_to_disk(self) -> None:
        reflection = self.reflector.analyze_traces(
            workflow_rows=[],
            reflection_rows=[],
            memory_rows=[],
        )
        self.reflector.persist(reflection)

        raw = json.loads(self.target_file.read_text(encoding="utf-8"))
        self.assertIn("generated_at", raw)
        self.assertIn("pattern_lines", raw)
        self.assertIsInstance(raw["pattern_lines"], list)


if __name__ == "__main__":
    unittest.main()
