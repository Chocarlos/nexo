from __future__ import annotations

import unittest
from dataclasses import dataclass

from nexo.job_planner import JobPlanner
from nexo.jobs import AgentJob


class FakeModelCaller:
    def __init__(self, response: str | list[str]) -> None:
        self.responses = list(response if isinstance(response, list) else [response])
        self.messages: list[list[dict[str, str]]] = []
        self.aliases: list[str] = []

    def call_model(self, messages, alias, **kwargs):
        self.messages.append(messages)
        self.aliases.append(alias)
        response = self.responses.pop(0) if self.responses else "not-json"
        return type("Result", (), {"response": response})()


@dataclass
class _FakeEntry:
    path: str
    dependencies: list[str]


class _FakeIndex:
    def __init__(self, files: list[_FakeEntry]) -> None:
        self.files = files

    def by_path(self) -> dict[str, _FakeEntry]:
        return {entry.path: entry for entry in self.files}


class _FakeInventory:
    def __init__(self) -> None:
        self.snapshot = _FakeIndex(
            [
                _FakeEntry("pruebas-nexo/README.md", []),
                _FakeEntry(
                    "pruebas-nexo/run_checks.py",
                    ["retail.discounts", "security.file_guard", "refactor.metrics_report"],
                ),
                _FakeEntry("pruebas-nexo/retail/discounts.py", []),
                _FakeEntry("pruebas-nexo/security/file_guard.py", []),
                _FakeEntry("pruebas-nexo/refactor/metrics_report.py", []),
                _FakeEntry("tests/README.md", []),
                _FakeEntry("chatbot/__init__.py", []),
            ]
        )

    def refresh(self):
        return self.snapshot

    def project_summary_text(self) -> str:
        return "fake inventory"


class JobPlannerTests(unittest.TestCase):
    def test_job_planner_builds_actions_from_llm_json(self) -> None:
        planner = JobPlanner(
            model_caller=FakeModelCaller(
                """```json
{"rationale":"leer archivo","confidence":0.74,"actions":[{"action_type":"read_file","args":{"path":"app.py"},"expected_output":"contenido"}]}
```"""
            )
        )
        job = AgentJob.create(kind="debug", objective="Inspect app", input_query="inspect app")

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertIsNotNone(result.plan)
        self.assertEqual(result.plan.actions[0].action_type, "read_file")
        self.assertAlmostEqual(result.plan.confidence, 0.74)

    def test_job_planner_ignores_model_preapproval_for_safe_plan(self) -> None:
        planner = JobPlanner(
            model_caller=FakeModelCaller(
                """```json
{"rationale":"leer y validar","confidence":0.74,"requires_approval":true,
"actions":[
{"action_type":"read_file","args":{"path":"pruebas-nexo/run_checks.py"}},
{"action_type":"run_tests","args":{"command":"python pruebas-nexo/run_checks.py"}}
]}
```"""
            )
        )
        job = AgentJob.create(
            kind="debug",
            objective="Arregla pruebas-nexo/ y valida con python pruebas-nexo/run_checks.py",
            input_query="sandbox",
        )

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertIsNotNone(result.plan)
        self.assertFalse(result.plan.requires_approval)

    def test_job_planner_falls_back_on_invalid_json(self) -> None:
        planner = JobPlanner(model_caller=FakeModelCaller("not-json"))
        job = AgentJob.create(kind="debug", objective="Inspect app", input_query="inspect app")

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertTrue(result.fallback_applied)
        self.assertEqual(result.fallback_reason, "planner_invalid_json")
        self.assertIsNotNone(result.plan)
        self.assertGreaterEqual(len(result.plan.actions), 1)
        self.assertIn("planner_invalid_json", result.errors)
        self.assertEqual(len(planner.model_caller.messages), 3)
        self.assertIn("respuesta anterior no pudo parsearse", planner.model_caller.messages[1][-1]["content"].lower())

    def test_fallback_global_search_uses_live_filesystem_instead_of_repo_rag(self) -> None:
        planner = JobPlanner(model_caller=None)
        job = AgentJob.create(
            kind="analysis",
            objective="busca el archivo config.py",
            input_query="busca el archivo config.py",
            artifacts={"expected_actions": ["search_files"]},
        )

        result = planner.plan(job)

        self.assertIsNotNone(result.plan)
        assert result.plan is not None
        self.assertEqual([action.action_type for action in result.plan.actions], ["search_files"])
        self.assertEqual(result.plan.actions[0].args["query"], "config.py")

    def test_job_planner_retries_and_recovers_from_invalid_json(self) -> None:
        planner = JobPlanner(
            model_caller=FakeModelCaller(
                [
                    "texto libre",
                    """```json
{"rationale":"ok","confidence":0.5,"actions":[{"action_type":"read_file","args":{"path":"app.py"}}]}
```""",
                ]
            )
        )
        job = AgentJob.create(kind="debug", objective="Inspect app", input_query="inspect app")

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertEqual(result.attempts, 2)
        self.assertGreater(result.estimated_tokens, 0)

    def test_job_planner_falls_back_on_unknown_action(self) -> None:
        planner = JobPlanner(model_caller=FakeModelCaller('{"actions":[{"action_type":"delete_everything"}]}'))
        job = AgentJob.create(kind="debug", objective="Inspect app", input_query="inspect app")

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertTrue(result.fallback_applied)
        self.assertIn("planner_unknown_action", result.errors)

    def test_planner_uses_job_model_route_hint(self) -> None:
        caller = FakeModelCaller(
            '{"rationale":"ok","confidence":0.5,"actions":[{"action_type":"read_file","args":{"path":"app.py"}}]}'
        )
        planner = JobPlanner(model_caller=caller)
        job = AgentJob.create(
            kind="debug",
            objective="Inspect app",
            input_query="inspect app",
            artifacts={"model_route_hint": "local_default"},
        )

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertEqual(caller.aliases[0], "local_default")

    def test_fallback_expands_explicit_sandbox_and_uses_harness_command(self) -> None:
        planner = JobPlanner(model_caller=FakeModelCaller("not-json"), inventory=_FakeInventory())
        job = AgentJob.create(
            kind="debug",
            objective="Arregla pruebas-nexo/ y valida con python pruebas-nexo/run_checks.py",
            input_query="sandbox",
            affected_paths=("tests/README.md", "chatbot/__init__.py"),
        )

        result = planner.plan(job)

        self.assertTrue(result.fallback_applied)
        self.assertIsNotNone(result.plan)
        read_action = next(action for action in result.plan.actions if action.action_type == "read_many_files")
        self.assertEqual(
            read_action.args["paths"][:5],
            [
                "pruebas-nexo/README.md",
                "pruebas-nexo/run_checks.py",
                "pruebas-nexo/refactor/metrics_report.py",
                "pruebas-nexo/retail/discounts.py",
                "pruebas-nexo/security/file_guard.py",
            ],
        )
        test_action = result.plan.actions[-1]
        self.assertEqual(test_action.action_type, "run_tests")
        self.assertEqual(test_action.args["command"], "python pruebas-nexo/run_checks.py")

    def test_valid_plan_defers_premature_patch_until_targets_are_read(self) -> None:
        planner = JobPlanner(
            model_caller=FakeModelCaller(
                """```json
{
  "rationale": "patch harness",
  "confidence": 0.7,
    "actions": [
    {"action_type": "read_file", "args": {"path": "pruebas-nexo/run_checks.py"}},
    {"action_type": "run_read_only_command", "args": {"command": "python pruebas-nexo/run_checks.py"}},
    {"action_type": "run_tests", "args": {"paths": ["pruebas-nexo/run_checks.py"]}},
    {"action_type": "propose_patch", "args": {
      "files_to_modify": ["pruebas-nexo/run_checks.py"],
      "modifications": [{"content": "print('fake')\\n"}]
    }}
  ]
}
```"""
            ),
            inventory=_FakeInventory(),
        )
        job = AgentJob.create(
            kind="debug",
            objective="Arregla pruebas-nexo/ y valida con python pruebas-nexo/run_checks.py",
            input_query="sandbox",
        )

        result = planner.plan(job)

        self.assertEqual(result.status, "PASS")
        self.assertIsNotNone(result.plan)
        action_types = [action.action_type for action in result.plan.actions]
        self.assertIn("read_many_files", action_types)
        self.assertNotIn("propose_patch", action_types)
        self.assertNotIn("run_read_only_command", action_types)
        self.assertEqual(action_types.count("run_tests"), 1)
        self.assertEqual(result.plan.actions[-1].args["command"], "python pruebas-nexo/run_checks.py")


if __name__ == "__main__":
    unittest.main()
