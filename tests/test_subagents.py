"""Tests for real isolated subagents (GAP-NEXO-009)."""

from __future__ import annotations

import unittest

from nexo.agent_profiles import default_agent_profile_registry
from nexo.context_items import ContextItem
from nexo.subagents import (
    SubAgentRunner,
    SubAgentScheduler,
    SubAgentTask,
    merge_into_parent,
)

REGISTRY = default_agent_profile_registry()


def _task(role: str, **kw) -> SubAgentTask:
    return SubAgentTask.from_profile(REGISTRY.get(role), parent_job_id="job_1", objective="o", **kw)


class _FakeStore:
    def __init__(self, items):
        self._items = {item.id: item for item in items}

    def get(self, item_id):
        return self._items.get(item_id)


class TestContract(unittest.TestCase):
    def test_from_profile_inherits_scope(self) -> None:
        task = _task("reviewer")
        self.assertEqual(task.role, "reviewer")
        self.assertEqual(task.output_contract, "review")
        self.assertIn("apply_patch", task.blocked_tools)
        self.assertIn("read_file", task.allowed_tools)

    def test_tool_allowed(self) -> None:
        task = _task("reviewer")
        self.assertTrue(task.tool_allowed("read_file"))
        self.assertFalse(task.tool_allowed("apply_patch"))


class TestRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = SubAgentRunner(profile_registry=REGISTRY)

    def test_readonly_returns_findings(self) -> None:
        result = self.runner.run(
            _task("reviewer"),
            execute_fn=lambda t, ctx, tools: {"findings": ["deuda en X"], "tools_used": ["read_file"]},
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.findings, ("deuda en X",))
        self.assertIsNone(result.proposed_patch)

    def test_tool_out_of_scope_blocked(self) -> None:
        result = self.runner.run(
            _task("reviewer"),
            execute_fn=lambda t, ctx, tools: {"tools_used": ["apply_patch"]},
        )
        self.assertEqual(result.status, "blocked")
        self.assertIn("fuera de scope", result.summary)

    def test_readonly_cannot_propose_patch(self) -> None:
        result = self.runner.run(
            _task("reviewer"),
            execute_fn=lambda t, ctx, tools: {"proposed_patch": {"changes": []}, "tools_used": ["read_file"]},
        )
        self.assertEqual(result.status, "blocked")  # output_contract=review

    def test_patch_role_proposes_but_does_not_apply(self) -> None:
        result = self.runner.run(
            _task("debugger"),
            execute_fn=lambda t, ctx, tools: {
                "proposed_patch": {"changes": [{"path": "a.py"}]},
                "tools_used": ["propose_patch"],
            },
        )
        self.assertEqual(result.status, "completed")
        self.assertIsNotNone(result.proposed_patch)  # proposed, NOT applied

    def test_subagent_failure_isolated(self) -> None:
        def boom(task, ctx, tools):
            raise RuntimeError("kaboom")

        result = self.runner.run(_task("reviewer"), execute_fn=boom)
        self.assertEqual(result.status, "failed")

    def test_scoped_context_only_sees_its_items(self) -> None:
        item_a = ContextItem(id="ctx_a", kind="text", origin="system", display_name="A", sanitized_preview="alpha")
        item_b = ContextItem(id="ctx_b", kind="text", origin="system", display_name="B", sanitized_preview="beta")
        runner = SubAgentRunner(profile_registry=REGISTRY, context_store=_FakeStore([item_a, item_b]))
        bundle = runner.scoped_context(_task("reviewer", context_item_ids=("ctx_a",)))
        self.assertEqual(len(bundle.items), 1)
        self.assertEqual(bundle.items[0].id, "ctx_a")


class TestSchedulerAndMerge(unittest.TestCase):
    def test_scheduler_runs_all(self) -> None:
        runner = SubAgentRunner(profile_registry=REGISTRY)
        scheduler = SubAgentScheduler(runner, max_concurrency=2)
        tasks = tuple(_task("reviewer") for _ in range(3))
        results = scheduler.run_all(tasks, execute_fn=lambda t, ctx, tools: {"findings": ["ok"]})
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r.status == "completed" for r in results))

    def test_merge_stages_patch_for_approval(self) -> None:
        runner = SubAgentRunner(profile_registry=REGISTRY)
        findings = runner.run(_task("reviewer"), execute_fn=lambda t, c, tl: {"findings": ["f"]})
        patch = runner.run(
            _task("debugger"),
            execute_fn=lambda t, c, tl: {
                "proposed_patch": {"changes": [{"path": "a"}]},
                "tools_used": ["propose_patch"],
            },
        )
        merged = merge_into_parent({"existing": 1}, [findings, patch])
        self.assertEqual(merged["existing"], 1)
        self.assertEqual(len(merged["subagent_results"]), 2)
        # the patch is staged for the parent's approval, not applied
        self.assertEqual(len(merged["subagent_proposed_patches"]), 1)


class TestDelegationContractsAndReceipts(unittest.TestCase):
    def test_delegation_contract_freeze_digest_and_validation(self) -> None:
        from nexo.subagent_acceptance import (
            DelegationContract,
            DelegationRequirement,
            checked_contract,
            parse_requirements,
        )

        reqs = parse_requirements(
            [
                {"id": "R1", "description": "Revisar codigo", "required_evidence": "review", "references": ["app.py"]},
                {"id": "R2", "description": "Proponer patch", "required_evidence": "patch"},
            ]
        )
        contract = DelegationContract.freeze("job_1", "Objetivo literal", 0, reqs, decomposition_source="explicit")
        record = {"contract": contract.to_dict(), "tasks": []}
        verified = checked_contract(record, job_id="job_1", delegation_id=contract.delegation_id)
        self.assertEqual(verified["objective"], "Objetivo literal")
        self.assertEqual(verified["decomposition_source"], "explicit")

        # Mutating requirements post-freeze breaks digest check
        record["contract"]["requirements"][0]["description"] = "alterado"
        with self.assertRaises(ValueError):
            checked_contract(record, job_id="job_1", delegation_id=contract.delegation_id)

        with self.assertRaises(ValueError):
            parse_requirements([{"id": "1bad", "description": "x", "required_evidence": "review"}])
        with self.assertRaises(ValueError):
            DelegationRequirement.parse({"id": "R1", "description": "x", "required_evidence": "unknown"})

    def test_subagent_result_roundtrip_and_legacy_normalization(self) -> None:
        from nexo.subagents import SubAgentResult

        modern = SubAgentResult(
            task_id="sub_1",
            role="reviewer",
            status="completed",
            delivery_state="delivered",
            receipt_id="dlg_1:sub_1",
            delegation_id="dlg_1",
            contract_digest="abc",
            parent_verdict="accepted",
            accredited=True,
            covered_requirement_ids=("R1",),
            evidence_refs=("delivery:sub_1",),
            decided_by="parent",
            decided_at="2026-11-26T10:00:00Z",
        )
        restored = SubAgentResult.from_dict(modern.to_dict())
        self.assertTrue(restored.accredited)
        self.assertEqual(restored.parent_verdict, "accepted")
        self.assertEqual(restored.covered_requirement_ids, ("R1",))

        # Legacy completed record lacks contract/delivery_state/parent_verdict -> legacy_unaccredited
        legacy = SubAgentResult.from_dict(
            {"task_id": "sub_old", "role": "reviewer", "status": "completed", "summary": "ok"}
        )
        self.assertEqual(legacy.status, "completed")
        self.assertEqual(legacy.parent_verdict, "legacy_unaccredited")
        self.assertFalse(legacy.accredited)
        self.assertTrue(legacy.legacy)

        # Even if tampered with accredited=True without delegation_id/decided_by=parent, never promotes
        tampered = SubAgentResult.from_dict(
            {
                "task_id": "sub_bad",
                "role": "reviewer",
                "status": "completed",
                "parent_verdict": "accepted",
                "accredited": True,
            }
        )
        self.assertFalse(tampered.accredited)
        self.assertEqual(tampered.parent_verdict, "pending")

    def test_merge_into_parent_upserts_by_task_id_preserving_siblings(self) -> None:
        from nexo.subagents import SubAgentResult

        first = SubAgentResult(
            task_id="sub_a",
            role="reviewer",
            status="completed",
            summary="primero",
            delivery_state="delivered",
            delegation_id="dlg_1",
            receipt_id="dlg_1:sub_a",
        )
        second = SubAgentResult(
            task_id="sub_b",
            role="debugger",
            status="completed",
            proposed_patch={"changes": [{"path": "x.py", "content": "1"}]},
            summary="segundo",
            delivery_state="delivered",
            delegation_id="dlg_2",
            receipt_id="dlg_2:sub_b",
        )
        merged1 = merge_into_parent({"sibling": "keep"}, [first])
        merged2 = merge_into_parent(merged1, [second])
        self.assertEqual(merged2["sibling"], "keep")
        ids = [item["task_id"] for item in merged2["subagent_results"]]
        self.assertEqual(set(ids), {"sub_a", "sub_b"})
        self.assertEqual(len(merged2["subagent_proposed_patches"]), 1)
        self.assertTrue(merged2["subagent_proposed_patches"][0]["patch_digest"])

    def test_requirement_verdicts_aggregation_rules(self) -> None:
        from nexo.jobs import AgentJob
        from nexo.mission_verification import MissionVerifier
        from nexo.subagent_acceptance import DelegationContract, DelegationRequirement, new_receipt, result_receipt

        contract = DelegationContract.freeze(
            "job_v",
            "Dos requisitos",
            0,
            (
                DelegationRequirement("R1", "Uno", "review"),
                DelegationRequirement("R2", "Dos", "review"),
            ),
        )
        contract_dict = contract.to_dict()
        initial = new_receipt(contract, (("sub_1", "reviewer"),))["tasks"][0]
        delivered = result_receipt(initial, {"status": "completed", "delivery_state": "delivered", "summary": "ok"})
        job = AgentJob(job_id="job_v", kind="review", objective="Dos requisitos", input_query="Dos")
        verifier = MissionVerifier()

        partial = verifier.delegation_verdicts(job, contract_dict, delivered, {"R1": ("accepted", "ok")})
        self.assertEqual(partial["parent_verdict"], "pending")
        self.assertFalse(partial["accredited"])

        rejected = verifier.delegation_verdicts(job, contract_dict, partial, {"R2": ("rejected", "incompleto")})
        self.assertEqual(rejected["parent_verdict"], "rejected")
        self.assertFalse(rejected["accredited"])

        accepted = verifier.delegation_verdicts(job, contract_dict, rejected, {"R2": ("accepted", "corregido")})
        self.assertEqual(accepted["parent_verdict"], "accepted")
        self.assertTrue(accepted["accredited"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
