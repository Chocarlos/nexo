from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_actions import ActionExecutor
from nexo.agent_runtime import AgentRuntime
from nexo.event_bus import EventBus
from nexo.inventory import ProjectInventory
from nexo.jobs import JobStatus
from nexo.operational_memory import OperationalMemory
from nexo.patcher import RepoPatcher
from nexo.project_context import ProjectContextManager
from nexo.shell_runner import SafeShellRunner


class SequentialModelCaller:
    def __init__(self, responses: tuple[str, ...]) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []

    def call_model(self, messages, alias, **kwargs):
        self.calls.append(messages[-1]["content"])
        if not self.responses:
            raise AssertionError("No quedan respuestas fake para el LLM")
        return type("Result", (), {"response": self.responses.pop(0)})()


class ReactiveAutonomousFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        workspace_root = Path(__file__).resolve().parents[2]
        self.root = workspace_root / ".test_tmp" / f"reactive-flow-{uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".git").mkdir(parents=True, exist_ok=True)
        (self.root / "app.py").write_text("def value():\n    return 1\n", encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_app.py").write_text(
            "import unittest\n\nclass Smoke(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        self.project_context = ProjectContextManager(self.root, ".chatbot_data")
        self.inventory = ProjectInventory(
            project_context=self.project_context,
            index_file=self.project_context.profile.index_file,
            max_file_chars=8000,
        )
        self.inventory.refresh()
        self.event_bus = EventBus.for_data_dir(self.project_context.profile.data_dir)
        self.operational_memory = OperationalMemory.for_data_dir(self.project_context.profile.data_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _runtime(self, model: SequentialModelCaller) -> AgentRuntime:
        return AgentRuntime.for_project(
            project_root=self.project_context.profile.root_path,
            data_dir=self.project_context.profile.data_dir,
            event_bus=self.event_bus,
            operational_memory=self.operational_memory,
            action_executor=ActionExecutor(
                project_context=self.project_context,
                inventory=self.inventory,
                shell_runner=SafeShellRunner(self.project_context.profile.root_path, timeout_seconds=20),
                patcher=RepoPatcher(self.project_context),
            ),
            model_caller=model,
            inventory=self.inventory,
        )

    def test_autonomous_job_end_to_end_reactive_llm_flow(self) -> None:
        model = SequentialModelCaller(
            (
                '{"rationale":"leer app","confidence":0.8,"actions":[{"action_type":"read_file","args":{"path":"app.py"}}]}',
                '{"status":"CONTINUE","rationale":"buscar tests","next_actions":[{"action_type":"search_repo","args":{"query":"test_app"}}]}',
                '{"status":"CONTINUE","rationale":"ejecutar tests","next_actions":[{"action_type":"run_tests","args":{}}]}',
                '{"status":"COMPLETE","completion_summary":"hay evidencia suficiente"}',
                '{"status":"COMPLETE","confidence":0.86,"summary":"objetivo cumplido","missing_items":[],"recommended_actions":[]}',
            )
        )
        runtime = self._runtime(model)
        job = runtime.create_job(
            kind="debug", objective="Inspeccionar app y tests", input_query="inspect", autonomous=True
        )

        first = runtime.run_next()
        second = runtime.run_next()
        third = runtime.run_next()

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNotNone(third)
        completed = runtime.get_job(job.job_id)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value)
        self.assertIn("working_memory", completed.artifacts)
        self.assertEqual(completed.artifacts["actions"][1]["action_type"], "search_repo")
        self.assertEqual(completed.artifacts["actions"][2]["action_type"], "run_tests")
        self.assertIn("completion_evaluation", completed.artifacts)

    def test_sensitive_autonomous_job_pauses_for_approval(self) -> None:
        model = SequentialModelCaller(
            (
                '{"rationale":"aplicar patch","confidence":0.8,'
                '"actions":[{"action_type":"apply_patch","args":{"changes":['
                '{"path":"app.py","operation":"replace","content":"def value():\\n    return 2\\n"}'
                "]}}]}",
            )
        )
        runtime = self._runtime(model)
        job = runtime.create_job(kind="patch", objective="Aplicar patch", input_query="patch", autonomous=True)

        paused = runtime.run_next()

        self.assertIsNotNone(paused)
        self.assertEqual(runtime.get_job(job.job_id).status, JobStatus.AWAITING_APPROVAL.value)
        self.assertIn("pending_action", runtime.get_job(job.job_id).artifacts)

    def test_incomplete_job_gets_recommended_actions_then_completes(self) -> None:
        model = SequentialModelCaller(
            (
                '{"rationale":"leer app","confidence":0.8,"actions":[{"action_type":"read_file","args":{"path":"app.py"}}]}',
                '{"status":"COMPLETE","completion_summary":"lectura lista"}',
                '{"status":"INCOMPLETE","confidence":0.5,"summary":"faltan tests","missing_items":["tests"],'
                '"recommended_actions":[{"action_type":"run_tests","args":{}}]}',
                '{"status":"COMPLETE","completion_summary":"tests ejecutados"}',
            )
        )
        runtime = self._runtime(model)
        job = runtime.create_job(kind="debug", objective="Leer y validar", input_query="validate", autonomous=True)

        first = runtime.run_next()
        second = runtime.run_next()

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        completed = runtime.get_job(job.job_id)
        self.assertEqual(completed.status, JobStatus.COMPLETED.value)
        self.assertEqual(completed.artifacts["actions"][1]["action_type"], "run_tests")


if __name__ == "__main__":
    unittest.main()
