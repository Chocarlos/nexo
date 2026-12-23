from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from uuid import uuid4

from nexo.agent_profiles import (
    AgentProfileRegistry,
    ProfileOrchestration,
    default_agent_profile_registry,
)


class ProfileContractTests(unittest.TestCase):
    def test_every_profile_has_orchestration_contract(self) -> None:
        for p in default_agent_profile_registry().list_profiles():
            d = p.to_dict()
            for key in (
                "allowed_tools",
                "blocked_tools",
                "model_route_hint",
                "test_strategy",
                "output_contract",
                "completion_criteria",
            ):
                self.assertIn(key, d)

    def test_allowed_tools_excludes_blocked(self) -> None:
        debugger = default_agent_profile_registry().get("debugger")
        self.assertIn("apply_patch", debugger.blocked_tools)
        self.assertNotIn("apply_patch", debugger.allowed_tools)
        self.assertFalse(debugger.governs_tool("apply_patch"))
        self.assertTrue(debugger.governs_tool("run_tests"))


class OrchestrationResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = AgentProfileRegistry()

    def test_debug_pipeline_blocks_apply_patch(self) -> None:
        profiles = self.registry.select_for_objective("corrige el bug X")
        orch = self.registry.resolve_orchestration(profiles)
        self.assertIn("debugger", orch.profile_names)
        self.assertFalse(orch.tool_allowed("apply_patch"))
        self.assertTrue(orch.tool_allowed("run_tests"))

    def test_validation_floor_is_max(self) -> None:
        profiles = self.registry.select_for_objective("corrige el bug X")
        orch = self.registry.resolve_orchestration(profiles)
        # debugger=3, test_writer=3 -> floor 3
        self.assertEqual(orch.validation_floor, 3)

    def test_strictest_risk_profile_wins(self) -> None:
        profiles = self.registry.select_for_objective("revisa seguridad y manejo de secret")
        orch = self.registry.resolve_orchestration(profiles)
        # security_auditor is strict -> strictest among selected
        self.assertIn(orch.risk_profile, {"strict", "read_only"})

    def test_test_strategy_strongest_wins(self) -> None:
        profiles = self.registry.select_for_objective("implementa y aplica feature")
        orch = self.registry.resolve_orchestration(profiles)
        # refactor_agent/test_writer use "full"
        self.assertEqual(orch.test_strategy, "full")

    def test_empty_profiles_safe_default(self) -> None:
        orch = self.registry.resolve_orchestration(())
        self.assertIsInstance(orch, ProfileOrchestration)
        self.assertTrue(orch.tool_allowed("anything"))  # no restriction

    def test_review_objective_is_read_only_pipeline(self) -> None:
        profiles = self.registry.select_for_objective("haz una revision del repo")
        orch = self.registry.resolve_orchestration(profiles)
        self.assertFalse(orch.tool_allowed("apply_patch"))
        self.assertFalse(orch.tool_allowed("propose_patch"))


class RuntimeOrchestrationIntegrationTests(unittest.TestCase):
    def test_runtime_stores_orchestration_and_raises_validation(self) -> None:
        from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore

        root = Path(__file__).resolve().parents[1] / ".test_tmp" / f"orch-{uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            store = JobStore(root / "jobs")
            runtime = AgentRuntime(job_store=store, executor=JobExecutor())
            job = runtime.create_job(
                kind="debug",
                objective="corrige el bug del traceback en el modulo",
                input_query="corrige el bug",
            )
            enriched = runtime.get_job(job.job_id)
            arts = enriched.artifacts
            self.assertIn("agent_orchestration", arts)
            orch = arts["agent_orchestration"]
            self.assertIn("debugger", orch["profile_names"])
            self.assertGreaterEqual(arts["validation_target_level"], 3)
            self.assertEqual(arts.get("test_strategy_hint"), "full")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_validation_gate_honors_profile_floor(self) -> None:
        from nexo.jobs import AgentJob
        from nexo.mission_validation import MissionValidationGate

        job = AgentJob.create(
            kind="analysis", objective="explica el router", input_query="explica"
        ).with_runtime_payload(artifacts={"agent_orchestration": {"validation_floor": 4}})
        verdict = MissionValidationGate().evaluate(job)
        # analysis would normally be LEVEL_0, but profile floor forces >= 4.
        self.assertGreaterEqual(int(verdict.decision.level), 4)


if __name__ == "__main__":
    unittest.main()
