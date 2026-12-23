from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from nexo.agent_actions import AgentAction
from nexo.job_decider import SUBMIT_DECISION_TOOL, JobStepDecider
from nexo.job_memory import JobWorkingMemory
from nexo.jobs import AgentJob
from nexo.llm_providers.base import ToolCall


class FakeModelCaller:
    def __init__(self, response: str | list[str]) -> None:
        self.responses = list(response if isinstance(response, list) else [response])
        self.messages: list[list[dict[str, str]]] = []
        self.aliases: list[str] = []

    def call_model(self, messages, alias, **kwargs):
        self.messages.append(messages)
        self.aliases.append(alias)
        response = self.responses.pop(0) if self.responses else "no-json"
        return type("Result", (), {"response": response})()


class _NativeToolCaller:
    """Fake que habla tools nativas: primera llamada devuelve submit_decision."""

    def __init__(self, tool_args: dict | None, json_response: str = "no-json") -> None:
        self._tool_args = tool_args
        self._json = json_response
        self.calls: list[dict] = []

    _registry_lock = __import__("contextlib").nullcontext()
    providers = {"local_fast": SimpleNamespace(supports_tools=lambda: True)}

    def call_model(self, messages, alias, **kwargs):
        self.calls.append({"kwargs": kwargs})
        if self._tool_args is not None:
            args, self._tool_args = self._tool_args, None
            call = ToolCall(id="d1", name="submit_decision", arguments=json.dumps(args))
            return SimpleNamespace(response="", tool_calls=(call,))
        return SimpleNamespace(response=self._json, tool_calls=())


class JobStepDeciderTests(unittest.TestCase):
    def test_decider_receives_working_memory_summary(self) -> None:
        action = AgentAction(action_type="read_file")
        completed = action.with_status("completed", result={"content": "router content"})
        memory = JobWorkingMemory(job_id="job_1").add_action_result(completed)
        decider = JobStepDecider(
            model_caller=FakeModelCaller(
                '{"status":"CONTINUE","rationale":"buscar tests","next_actions":[{"action_type":"search_repo","args":{"query":"router tests"}}]}'
            )
        )

        decision = decider.decide_next(AgentJob.create(kind="debug", objective="fix", input_query="fix"), memory)

        self.assertEqual(decision.status, "CONTINUE")
        self.assertEqual(decision.next_actions[0].action_type, "search_repo")
        self.assertIn("router content", decider.model_caller.messages[0][1]["content"])

    def test_reactive_loop_falls_back_on_invalid_decision(self) -> None:
        decider = JobStepDecider(model_caller=FakeModelCaller("no-json"))

        decision = decider.decide_next(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"),
            JobWorkingMemory(job_id="job_1"),
        )

        self.assertEqual(decision.status, "CONTINUE")
        self.assertTrue(decision.fallback_applied)
        self.assertEqual(decision.fallback_reason, "decider_invalid_json")
        self.assertGreaterEqual(len(decision.next_actions), 1)
        self.assertEqual(len(decider.model_caller.messages), 3)

    def test_decider_retries_invalid_json_then_continues(self) -> None:
        decider = JobStepDecider(
            model_caller=FakeModelCaller(
                [
                    "texto libre",
                    '{"status":"CONTINUE","rationale":"buscar","next_actions":[{"action_type":"search_repo","args":{"query":"x"}}]}',
                ]
            )
        )

        decision = decider.decide_next(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"),
            JobWorkingMemory(job_id="job_1"),
        )

        self.assertEqual(decision.status, "CONTINUE")
        self.assertEqual(decision.attempts, 2)
        self.assertGreater(decision.estimated_tokens, 0)

    def test_decider_uses_job_model_route_hint(self) -> None:
        caller = FakeModelCaller(
            '{"status":"CONTINUE","rationale":"buscar tests","next_actions":[{"action_type":"search_repo","args":{"query":"router tests"}}]}'
        )
        decider = JobStepDecider(model_caller=caller)
        job = AgentJob.create(
            kind="debug",
            objective="fix",
            input_query="fix",
            artifacts={"agent_orchestration": {"model_route_hint": "local_default"}},
        )

        decider.decide_next(job, JobWorkingMemory(job_id=job.job_id))

        self.assertEqual(caller.aliases[0], "local_default")

    def test_decider_fallback_uses_explicit_harness_command(self) -> None:
        decider = JobStepDecider(model_caller=FakeModelCaller("no-json"))
        job = AgentJob.create(
            kind="debug",
            objective="corrige sandbox y valida con python pruebas-nexo/run_checks.py",
            input_query="fix",
        )
        memory = (
            JobWorkingMemory(job_id=job.job_id)
            .add_action_result(AgentAction(action_type="read_file").with_status("completed", result={"content": "x"}))
            .add_action_result(AgentAction(action_type="read_file").with_status("completed", result={"content": "y"}))
        )

        decision = decider.decide_next(job, memory)

        self.assertEqual(decision.next_actions[0].action_type, "run_tests")
        self.assertEqual(decision.next_actions[0].args["command"], "python pruebas-nexo/run_checks.py")

    def test_decider_replaces_ambiguous_run_tests_when_harness_is_explicit(self) -> None:
        decider = JobStepDecider(
            model_caller=FakeModelCaller(
                '{"status":"CONTINUE","rationale":"validar","next_actions":['
                '{"action_type":"run_tests","args":{}},'
                '{"action_type":"read_file","args":{"paths":["pruebas-nexo/retail/discounts.py"]}}'
                "]}"
            )
        )
        job = AgentJob.create(
            kind="debug",
            objective="corrige sandbox y valida con python pruebas-nexo/run_checks.py",
            input_query="fix",
        )

        decision = decider.decide_next(job, JobWorkingMemory(job_id=job.job_id))

        action_types = [action.action_type for action in decision.next_actions]
        self.assertNotIn("read_file", action_types)
        self.assertIn("read_many_files", action_types)
        self.assertEqual(decision.next_actions[-1].action_type, "run_tests")
        self.assertEqual(decision.next_actions[-1].args["command"], "python pruebas-nexo/run_checks.py")

    def test_decider_does_not_repeat_failed_harness_without_write(self) -> None:
        decider = JobStepDecider(
            model_caller=FakeModelCaller(
                '{"status":"CONTINUE","rationale":"validar","next_actions":['
                '{"action_type":"run_tests","args":{"command":"python pruebas-nexo/run_checks.py"}},'
                '{"action_type":"search_repo","args":{"query":"discounts"}}'
                "]}"
            )
        )
        job = AgentJob.create(
            kind="debug",
            objective="corrige sandbox y valida con python pruebas-nexo/run_checks.py",
            input_query="fix",
        )
        test_action = AgentAction(action_type="run_tests", args={"command": "python pruebas-nexo/run_checks.py"})
        memory = JobWorkingMemory(job_id=job.job_id).add_action_result(
            test_action.with_status(
                "completed",
                result={
                    "command": "python C:/repo/pruebas-nexo/run_checks.py",
                    "returncode": 1,
                },
            )
        )

        decision = decider.decide_next(job, memory)

        self.assertEqual([action.action_type for action in decision.next_actions], ["search_repo"])

    def test_decider_does_not_repeat_failed_harness_after_patch(self) -> None:
        decider = JobStepDecider(
            model_caller=FakeModelCaller(
                '{"status":"CONTINUE","rationale":"validar","next_actions":['
                '{"action_type":"run_tests","args":{"command":"python pruebas-nexo/run_checks.py"}},'
                '{"action_type":"search_repo","args":{"query":"discounts"}}'
                "]}"
            )
        )
        job = AgentJob.create(
            kind="debug",
            objective="corrige sandbox y valida con python pruebas-nexo/run_checks.py",
            input_query="fix",
        )
        patch_action = AgentAction(action_type="apply_patch", args={"changes": [{"path": "pruebas-nexo/a.py"}]})
        test_action = AgentAction(action_type="run_tests", args={"command": "python pruebas-nexo/run_checks.py"})
        memory = (
            JobWorkingMemory(job_id=job.job_id)
            .add_action_result(patch_action.with_status("completed", result={"applied_paths": ["pruebas-nexo/a.py"]}))
            .add_action_result(
                test_action.with_status(
                    "completed",
                    result={"command": "python C:/repo/pruebas-nexo/run_checks.py", "returncode": 1},
                )
            )
        )

        decision = decider.decide_next(job, memory)

        self.assertEqual([action.action_type for action in decision.next_actions], ["search_repo"])

    def test_decider_rebases_patch_paths_to_explicit_observed_target(self) -> None:
        decider = JobStepDecider(
            model_caller=FakeModelCaller(
                '{"status":"CONTINUE","rationale":"reparar","next_actions":['
                '{"action_type":"apply_patch","args":{"changes":['
                '{"path":"retail/discounts.py","operation":"replace","content":"def ok():\\n    return True\\n"}'
                "]}}]}"
            )
        )
        job = AgentJob.create(
            kind="debug",
            objective="corrige pruebas-nexo/ y valida con python pruebas-nexo/run_checks.py",
            input_query="fix",
        )
        memory = (
            JobWorkingMemory(job_id=job.job_id)
            .add_action_result(
                AgentAction(action_type="read_many_files").with_status(
                    "completed",
                    result={
                        "paths": ["C:/repo/pruebas-nexo/retail/discounts.py"],
                        "content": "def calculate_total():\n    pass\n",
                    },
                )
            )
            .add_action_result(
                AgentAction(action_type="run_tests", args={"command": "python pruebas-nexo/run_checks.py"}).with_status(
                    "completed",
                    result={"command": "python C:/repo/pruebas-nexo/run_checks.py", "returncode": 1},
                )
            )
        )

        decision = decider.decide_next(job, memory)

        self.assertEqual(decision.next_actions[0].action_type, "apply_patch")
        self.assertEqual(
            decision.next_actions[0].args["changes"][0]["path"],
            "pruebas-nexo/retail/discounts.py",
        )
        self.assertEqual(decision.next_actions[-1].action_type, "run_tests")


class NativeSubmitDecisionTests(unittest.TestCase):
    """#0220: decision via tool nativa submit_decision con fallback JSON intacto."""

    def test_decision_via_submit_decision_sin_fallback(self) -> None:
        caller = _NativeToolCaller(
            {
                "status": "CONTINUE",
                "rationale": "seguir investigando",
                "next_actions": [{"action_type": "search_repo", "args": {"query": "router"}}],
                "confidence": 0.7,
            }
        )
        decider = JobStepDecider(model_caller=caller)

        decision = decider.decide_next(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"), JobWorkingMemory(job_id="job_1")
        )

        self.assertEqual(decision.status, "CONTINUE")
        self.assertFalse(decision.fallback_applied)
        self.assertEqual(decision.next_actions[0].action_type, "search_repo")
        self.assertEqual(decision.attempts, 1)
        self.assertAlmostEqual(decision.confidence, 0.7)
        # La llamada nativa llevo la tool con el schema rico.
        tools = caller.calls[0]["kwargs"].get("tools") or ()
        self.assertEqual(tools[0].name, "submit_decision")
        self.assertEqual(
            tools[0].parameters["properties"]["status"]["enum"],
            ["BLOCKED", "COMPLETE", "CONTINUE", "NEED_APPROVAL"],
        )

    def test_args_invalidos_caen_al_camino_json(self) -> None:
        valid_json = '{"status":"BLOCKED","blocked_reason":"sin salida"}'
        caller = _NativeToolCaller({"status": "CHAU"}, json_response=valid_json)
        decider = JobStepDecider(model_caller=caller)

        decision = decider.decide_next(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"), JobWorkingMemory(job_id="job_1")
        )

        self.assertEqual(decision.status, "BLOCKED")
        self.assertFalse(decision.fallback_applied)
        self.assertEqual(decision.blocked_reason, "sin salida")
        # Dos llamadas: la nativa invalida y la JSON valida.
        self.assertEqual(len(caller.calls), 2)

    def test_provider_sin_tools_usa_solo_json(self) -> None:
        caller = _NativeToolCaller({"status": "COMPLETE", "completion_summary": "listo"})
        caller.providers = {"local_fast": SimpleNamespace(supports_tools=lambda: False)}
        decider = JobStepDecider(model_caller=caller)

        decision = decider.decide_next(
            AgentJob.create(kind="debug", objective="fix", input_query="fix"), JobWorkingMemory(job_id="job_1")
        )

        # Sin soporte nativo no hay llamada con tools; cae al JSON ("no-json" -> fallback).
        self.assertTrue(all(not (call["kwargs"].get("tools") or ()) for call in caller.calls))
        self.assertEqual(len(caller.calls), 3)  # JSON con 2 reintentos
        self.assertTrue(decision.fallback_applied)

    def test_schema_de_la_tool_enumera_action_types(self) -> None:
        items = SUBMIT_DECISION_TOOL.parameters["properties"]["next_actions"]["items"]
        self.assertIn("search_repo", items["properties"]["action_type"]["enum"])
        self.assertIn("read_file", items["properties"]["action_type"]["enum"])


if __name__ == "__main__":
    unittest.main()
