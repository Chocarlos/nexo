from __future__ import annotations

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from nexo.agent_runtime import AgentRuntime
from nexo.jobs import AgentJob, JobStatus
from nexo.runtime.budget_ledger import BudgetLedger
from nexo.runtime.storage import JobStore
from nexo.subagent_runtime import run_subagents
from nexo.subagents import SubAgentTask


class _EchoModelCaller:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls = 0

    def call_model(self, messages, model_alias, *, task_reason="", notify_on_fallback=False):
        with self.lock:
            self.calls += 1
        return SimpleNamespace(
            response=json.dumps(
                {
                    "summary": f"ok:{task_reason}",
                    "findings": [f"f:{task_reason}"],
                    "artifact_refs": [],
                    "tools_used": [],
                    "delivery_state": "delivered",
                }
            ),
            prompt_tokens=10,
            output_tokens=5,
        )


class BudgetAndSubagentConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_interleaved_10_plus_37_equals_47_across_50_runs(self) -> None:
        """50/50 interleaved two-thread charge + concurrent artifact projection preserves 10+37=47."""
        data_dir = self.tmp / "data50"
        store = JobStore.for_data_dir(data_dir)
        ledger = BudgetLedger(data_dir)

        for iteration in range(50):
            job = store.create(AgentJob.create(kind="task", objective=f"iter-{iteration}", input_query="q"))
            barrier = threading.Barrier(2)

            def writer_ten(jid: str = job.job_id, idx: int = iteration, gate: threading.Barrier = barrier) -> None:
                gate.wait(timeout=5)
                ledger.record_usage(jid, f"w10:{idx}", component="planner", delta_tokens=10, origin="measured")
                proj = ledger.artifact_projection(jid)
                store.project_artifacts_delta(
                    jid,
                    {"llm_usage": proj, "tag_ten": True},
                    owned_keys={"llm_usage", "tag_ten"},
                )

            def writer_thirty_seven(
                jid: str = job.job_id, idx: int = iteration, gate: threading.Barrier = barrier
            ) -> None:
                gate.wait(timeout=5)
                ledger.record_usage(jid, f"w37:{idx}", component="decider", delta_tokens=37, origin="measured")
                proj = ledger.artifact_projection(jid)
                store.project_artifacts_delta(
                    jid,
                    {"llm_usage": proj, "tag_thirty_seven": 37},
                    owned_keys={"llm_usage", "tag_thirty_seven"},
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(writer_ten)
                f2 = pool.submit(writer_thirty_seven)
                f1.result(timeout=10)
                f2.result(timeout=10)

            persisted = store.get(job.job_id)
            self.assertEqual(persisted.artifacts["llm_usage"]["estimated_tokens"], 47, f"iter={iteration}")
            self.assertEqual(persisted.artifacts["llm_usage"]["measured_tokens"], 47)
            self.assertTrue(persisted.artifacts.get("tag_ten"))
            self.assertEqual(persisted.artifacts.get("tag_thirty_seven"), 37)

    def test_run_subagents_returns_delta_without_re_sending_parent_artifacts(self) -> None:
        caller = _EchoModelCaller()
        tasks = (
            SubAgentTask(
                task_id="t_delta",
                role="reviewer",
                parent_job_id="p_delta",
                objective="Inspect",
                output_contract="review",
                allowed_tools=(),
            ),
        )
        out = run_subagents(tasks=tasks, model_caller=caller, parent_artifacts={"big_parent_blob": "SHOULD_NOT_ECHO"})
        self.assertNotIn("big_parent_blob", out["artifacts_delta"])
        self.assertIn("subagent_results", out["artifacts_delta"])
        self.assertEqual(out["artifacts"]["big_parent_blob"], "SHOULD_NOT_ECHO")

        out_default = run_subagents(tasks=tasks, model_caller=caller)
        self.assertEqual(out_default["artifacts"], out_default["artifacts_delta"])

    def test_two_interleaved_children_and_runtime_reopen_with_legacy_balance(self) -> None:
        data_dir = self.tmp / "rt_data"
        root = self.tmp / "proj"
        root.mkdir(parents=True, exist_ok=True)
        store = JobStore.for_data_dir(data_dir)
        legacy_job = store.create(
            AgentJob(
                job_id="job_reopen01",
                kind="task",
                objective="Interleaved children",
                input_query="Revisar auth y config",
                status=JobStatus.RUNNING.value,
                artifacts={"llm_usage": {"estimated_tokens": 100}, "llm_token_budget": 160},
            )
        )

        rt1 = AgentRuntime(job_store=store, project_root=root, data_dir=data_dir)
        rt2 = AgentRuntime(job_store=JobStore.for_data_dir(data_dir), project_root=root, data_dir=data_dir)
        caller = _EchoModelCaller()
        rt1.configure_reasoning(model_caller=caller)
        rt2.configure_reasoning(model_caller=caller)

        barrier = threading.Barrier(2)

        def delegate_first():
            barrier.wait(timeout=5)
            return rt1.run_subagents_for_job(legacy_job.job_id, roles=("reviewer",), objective="Rev A")

        def delegate_second():
            barrier.wait(timeout=5)
            return rt2.run_subagents_for_job(legacy_job.job_id, roles=("architect",), objective="Arch B")

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(delegate_first)
            f2 = pool.submit(delegate_second)
            res1 = f1.result(timeout=15)
            res2 = f2.result(timeout=15)

        self.assertIsNotNone(res1)
        self.assertIsNotNone(res2)
        final_job = store.get(legacy_job.job_id)
        roles = {row["role"] for row in final_job.artifacts["subagent_results"]}
        self.assertEqual(roles, {"reviewer", "architect"})
        self.assertEqual(len(final_job.artifacts["subagent_contracts"]), 2)
        self.assertEqual(final_job.artifacts["llm_usage"]["total_tokens"], 130)
        entries = BudgetLedger(data_dir).list_entries(legacy_job.job_id)
        for delegated in (res1, res2):
            task_id = delegated["results"][0]["task_id"]
            op_id = f"subagent:{delegated['delegation_id']}:{task_id}:1"
            receipt = next(row for row in entries if row["op_id"] == op_id)
            self.assertEqual(receipt["estimated_tokens"], 15)
            self.assertEqual(receipt["origin"], "measured")

        # Simulate reopen after crash/restart + charge with BudgetLedger migrating legacy balance once.
        reopened_rt = AgentRuntime(job_store=JobStore.for_data_dir(data_dir), project_root=root, data_dir=data_dir)
        updated = reopened_rt.executor._record_llm_usage(
            store.get(legacy_job.job_id),
            "evaluator",
            SimpleNamespace(prompt_tokens=10, output_tokens=20, attempts=1),
        )
        # The ledger commit survives a cut before projecting the new total into JobStore.
        reopened_after_charge = AgentRuntime(
            job_store=JobStore.for_data_dir(data_dir), project_root=root, data_dir=data_dir
        )
        stale_job = store.get(legacy_job.job_id)
        self.assertEqual(stale_job.artifacts["llm_usage"]["total_tokens"], 130)
        blocked = reopened_after_charge.executor._block_if_llm_budget_exceeded(stale_job, "planner")
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked.status, JobStatus.BLOCKED.value)
        store.project_artifacts_delta(
            legacy_job.job_id,
            {"llm_usage": updated.artifacts["llm_usage"]},
            owned_keys={"llm_usage"},
        )
        reopened_again = BudgetLedger(data_dir).get_projection(legacy_job.job_id)
        self.assertEqual(reopened_again.total_tokens, 160)
        self.assertEqual(reopened_again.measured_tokens, 60)
        self.assertEqual(reopened_again.estimated_tokens, 100)
