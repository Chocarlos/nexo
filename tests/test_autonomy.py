from __future__ import annotations

import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from nexo.autonomy import (
    AgentMission,
    AutonomyLevel,
    MissionApproval,
    MissionController,
    MissionStatus,
    MissionToolCall,
    ObjectiveEvaluator,
)
from nexo.intent_classifier import IntentClassification, IntentKind
from nexo.tools import ToolResult


class FakeToolRegistry:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def execute(self, name: str, **kwargs: object) -> ToolResult:
        self.calls.append((name, kwargs))
        if name == "retrieve_context":
            return ToolResult(name, "ok", "contexto", {"selected_paths": ["chatbot/jobs.py"]})
        if name == "run_tests":
            return ToolResult(
                name,
                "ok",
                "OK",
                {"command": "python -m pytest -q", "returncode": 0},
            )
        return ToolResult(name, "ok", "ok")


class MissionControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[1]
        self.root = workspace_root / ".test_tmp" / f"mission-{uuid4().hex}"
        self.data_dir = self.root / ".chatbot_data" / "project"
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_creates_mission_from_natural_language(self) -> None:
        controller = MissionController(data_dir=self.data_dir)
        intent = IntentClassification(IntentKind.AUTONOMOUS_MISSION, 0.9, "accion", "depuracion", "high")

        mission = controller.create_mission("corrige jobs y corre tests", intent)

        self.assertTrue(mission.mission_id.startswith("mission_"))
        self.assertEqual(mission.autonomy_level, AutonomyLevel.SAFE_AUTO.value)
        self.assertTrue((self.data_dir / "missions" / f"{mission.mission_id}.json").exists())

    def test_run_persists_completed_mission_with_executor(self) -> None:
        controller = MissionController(data_dir=self.data_dir, tools=FakeToolRegistry())
        intent = IntentClassification(IntentKind.AUTONOMOUS_MISSION, 0.9, "accion", "programacion", "high")

        result = controller.run("crea modulo simple con tests", intent, executor=None)

        self.assertIn("Mision autonoma iniciada", result.rendered)
        self.assertEqual(result.mission.status, MissionStatus.COMPLETED.value)

    def test_mission_controller_does_not_complete_from_text_only(self) -> None:
        controller = MissionController(data_dir=self.data_dir)
        intent = IntentClassification(IntentKind.AUTONOMOUS_MISSION, 0.9, "accion", "programacion", "high")

        result = controller.run("crea modulo simple", intent, executor=lambda mission: "hecho y validado")

        self.assertNotEqual(result.mission.status, MissionStatus.COMPLETED.value)

    def test_evaluator_does_not_complete_with_pending_approval(self) -> None:
        mission = MissionController(data_dir=self.data_dir).create_mission(
            "modifica .env",
            IntentClassification(IntentKind.AUTONOMOUS_MISSION, 0.9, "accion", "programacion", "high"),
        )
        mission = mission.with_summary("pendiente", completed=False, confidence=0.4)
        mission = replace(
            mission,
            approvals_required=(MissionApproval("archivo sensible", "modificar .env", "FILE_CREATE"),),
        )

        self.assertEqual(ObjectiveEvaluator().evaluate(mission), MissionStatus.AWAITING_APPROVAL)

    def test_evaluator_does_not_complete_from_tests_run_without_result(self) -> None:
        mission = AgentMission.create(
            objective="audita el runtime completo",
            original_user_input="audita el runtime completo",
        )
        mission = replace(mission, tests_run=("python -m pytest -q",))

        self.assertEqual(ObjectiveEvaluator().evaluate(mission), MissionStatus.PARTIALLY_COMPLETED)

    def test_evaluator_does_not_complete_from_objective_completed_without_evidence(self) -> None:
        mission = AgentMission.create(
            objective="implementa el parser JSON",
            original_user_input="implementa el parser JSON",
        )
        mission = replace(mission, objective_completed=True, final_confidence=0.99)

        self.assertEqual(ObjectiveEvaluator().evaluate(mission), MissionStatus.PARTIALLY_COMPLETED)

    def test_evaluator_completes_test_objective_with_passing_test_tool(self) -> None:
        mission = AgentMission.create(
            objective="deja tests pasando",
            original_user_input="deja tests pasando",
        )
        mission = replace(
            mission,
            tool_calls=(
                MissionToolCall(
                    "run_tests",
                    "ok",
                    {"command": "python -m pytest -q", "returncode": 0},
                ),
            ),
        )

        self.assertEqual(ObjectiveEvaluator().evaluate(mission), MissionStatus.COMPLETED)

    def test_evaluator_does_not_complete_broad_objective_from_generic_green_tests(self) -> None:
        mission = AgentMission.create(
            objective="audita el runtime completo",
            original_user_input="audita el runtime completo",
        )
        mission = replace(
            mission,
            tool_calls=(
                MissionToolCall(
                    "run_tests",
                    "ok",
                    {"command": "python -m pytest -q", "returncode": 0},
                ),
            ),
        )

        self.assertEqual(ObjectiveEvaluator().evaluate(mission), MissionStatus.PARTIALLY_COMPLETED)

    def test_mission_controller_uses_tool_registry_not_command_handler(self) -> None:
        tools = FakeToolRegistry()
        controller = MissionController(data_dir=self.data_dir, tools=tools)
        controller.command_handler = object()  # type: ignore[attr-defined]
        intent = IntentClassification(IntentKind.AUTONOMOUS_MISSION, 0.9, "accion", "depuracion", "high")

        result = controller.run("revisa jobs y deja tests pasando", intent, executor=None)

        called_names = [name for name, _ in tools.calls]
        self.assertIn("inspect_project", called_names)
        self.assertIn("retrieve_context", called_names)
        self.assertIn("run_tests", called_names)
        self.assertIn("chatbot/jobs.py", result.mission.files_read)
        self.assertIn("python -m pytest -q", result.mission.tests_run)
        self.assertNotIn("command_handler", MissionController.__dict__)


if __name__ == "__main__":
    unittest.main()
