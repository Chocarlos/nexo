"""End-to-end tests for I1.1-I1.4 delegation across CLI, runtime, JobStore, and Bridge."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import nexo.cli as cli
from nexo.agent_runtime import AgentRuntime, JobExecutor, JobStore
from nexo.bridge.mission_projection import MissionTracker
from nexo.commands.builtin import BuiltinCommandPlugin
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from nexo.reporting import ReportGenerator
from nexo.tool_evidence import ToolEvidenceLedger
from tests.terminal_bridge_harness import EngineProbe
from tests.test_bridge_missions import INTENT


class _ScriptedModelCaller:
    """Minimal provider-level caller implementing the model_caller.call_model contract."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def call_model(self, messages, model_alias, *, task_reason: str = "", notify_on_fallback: bool = False):
        self.calls.append({"messages": list(messages), "alias": model_alias, "task_reason": task_reason})
        if not self._responses:
            raise AssertionError("No hay mas respuestas programadas")
        return SimpleNamespace(response=self._responses.pop(0))


def _command_context(runtime: AgentRuntime) -> SimpleNamespace:
    return SimpleNamespace(
        agent_runtime=runtime,
        tool_registry=getattr(getattr(runtime.executor, "action_executor", None), "tool_registry", None),
        project_context=None,
        pending_action=None,
        pending_patch=None,
    )


def _run_missions_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    captured = capsys.readouterr()
    return int(raised.value.code or 0), captured.out, captured.err


def _seed_mission_with_job(
    probe: EngineProbe,
    conversation_id: str,
    *,
    objective: str = "Audita seguridad y calidad del modulo",
    artifacts: dict[str, object] | None = None,
    job_status: str = "completed",
    mission_status: str = "completed",
) -> tuple[str, str]:
    store = ConversationScopeStore(probe.data_root)
    catalog = ConversationCatalog(store)
    catalog.create(conversation_id, title="Mision I1 E2E")
    scope = store.load(conversation_id).open_as_project(probe.project, data_root=probe.data_root)
    store.save(scope)

    engine = probe.make_engine(conversation_id, probe.data_root)
    try:
        tracker = MissionTracker(engine, conversation_id, "i1-e2e-seed", lambda _: None)
        mission = engine.mission_controller.create_mission(objective, INTENT)
        mission = replace(mission, status=mission_status, final_summary="## Resultado\nRevision completada")
        engine.mission_controller.save(mission)
        tracker.finish()
        runtime = engine.agent_runtime
        base_artifacts: dict[str, object] = {"mission_id": mission.mission_id, "max_decision_steps": 12}
        if artifacts:
            base_artifacts.update(artifacts)
        job = runtime.create_job(
            kind="review",
            objective=objective,
            input_query=objective,
            artifacts=base_artifacts,
        )
        job = replace(job, status=job_status)
        runtime.job_store.save(job)
        return mission.mission_id, job.job_id
    finally:
        engine.close()


def test_e2e_cli_default_reviewer_freeze_deliver_review_and_reopen(tmp_path: Path) -> None:
    store_dir = tmp_path / "jobs"
    runtime = AgentRuntime(job_store=JobStore(store_dir), executor=JobExecutor(), data_dir=tmp_path)
    caller = _ScriptedModelCaller(
        [
            json.dumps(
                {
                    "summary": "Revision limpia sin defectos criticos",
                    "findings": [],
                    "artifact_refs": ["app.py"],
                    "tools_used": [],
                    "delivery_state": "delivered",
                    "limits": ["solo inspeccion estatica"],
                    "parent_verdict": "accepted",
                    "accredited": True,
                }
            )
        ]
    )
    runtime.model_caller = caller
    job = runtime.create_job(kind="review", objective="Revisa app.py", input_query="Revisa app.py")
    plugin = BuiltinCommandPlugin()

    # 1. Dispatch default reviewer via /mission subagents
    dispatched = plugin.handle(f"/mission subagents {job.job_id}", _command_context(runtime))
    assert "Despachados: 1" in dispatched.user_message
    assert "rol=reviewer" in dispatched.user_message
    assert "entrega=delivered" in dispatched.user_message
    assert "veredicto=pending" in dispatched.user_message

    # 2. Query receipts before parent decision: delivered but unaccredited
    before_receipts = plugin.handle(f"/mission subagent-receipts {job.job_id}", _command_context(runtime))
    parsed_before = json.loads(before_receipts.user_message)
    assert len(parsed_before) == 1
    delegation_id = parsed_before[0]["contract"]["delegation_id"]
    task_receipt = parsed_before[0]["tasks"][0]
    task_id = task_receipt["task_id"]
    assert task_receipt["delivery_state"] == "delivered"
    assert task_receipt["parent_verdict"] == "pending"
    assert task_receipt["accredited"] is False

    # 3. Parent records explicit per-requirement acceptance via /mission subagent-review
    decisions_json = json.dumps({"R1": {"verdict": "accepted", "reason": "revision completa y justificada"}})
    reviewed = plugin.handle(
        f"/mission subagent-review {job.job_id} {delegation_id} {task_id} {decisions_json}",
        _command_context(runtime),
    )
    reviewed_payload = json.loads(reviewed.user_message)
    assert reviewed_payload["parent_verdict"] == "accepted"
    assert reviewed_payload["accredited"] is True
    assert reviewed_payload["decided_by"] == "parent"
    assert reviewed_payload["covered_requirement_ids"] == ["R1"]
    assert reviewed_payload["missing_requirement_ids"] == []

    # 4. Reopen JobStore & AgentRuntime from disk and verify durable persistence
    reopened_runtime = AgentRuntime(job_store=JobStore(store_dir), executor=JobExecutor(), data_dir=tmp_path)
    reopened_receipts = reopened_runtime.subagent_receipts(job.job_id)
    assert reopened_receipts[0]["tasks"][0]["parent_verdict"] == "accepted"
    assert reopened_receipts[0]["tasks"][0]["accredited"] is True
    reopened_job = JobStore(store_dir).get(job.job_id)
    assert reopened_job.artifacts["subagent_results"][0]["parent_verdict"] == "accepted"
    assert reopened_job.artifacts["subagent_results"][0]["accredited"] is True


def test_e2e_cli_rejects_unknown_roles_and_invalid_json_without_false_completion(tmp_path: Path) -> None:
    store_dir = tmp_path / "jobs"
    runtime = AgentRuntime(job_store=JobStore(store_dir), executor=JobExecutor(), data_dir=tmp_path)
    caller = _ScriptedModelCaller(["no soy json", "tampoco json"])
    runtime.model_caller = caller
    job = runtime.create_job(kind="review", objective="Revisa el codigo", input_query="Revisa el codigo")
    plugin = BuiltinCommandPlugin()

    # Unknown role batch must reject with Despachados: 0 and 0 model calls
    rejected = plugin.handle(f"/mission subagents {job.job_id} --roles review,patch", _command_context(runtime))
    assert "Roles desconocidos" in rejected.user_message
    assert "Despachados: 0" in rejected.user_message
    assert len(caller.calls) == 0
    assert JobStore(store_dir).list_delegations(job.job_id) == []

    # Exhausted invalid JSON must fail honestly and never mark delivered or accepted
    failed = plugin.handle(f"/mission subagents {job.job_id} --roles reviewer", _command_context(runtime))
    assert "Despachados: 1" in failed.user_message
    assert "status=failed motivo=invalid_json_output" in failed.user_message
    assert "entrega=not_delivered" in failed.user_message
    assert len(caller.calls) == 2

    reopened_receipts = runtime.subagent_receipts(job.job_id)
    task_receipt = reopened_receipts[0]["tasks"][0]
    assert task_receipt["status"] == "failed"
    assert task_receipt["error_code"] == "invalid_json_output"
    assert task_receipt["delivery_state"] == "not_delivered"
    assert task_receipt["parent_verdict"] == "pending"
    assert task_receipt["accredited"] is False


def test_e2e_missions_cli_show_report_and_c5_closed_projection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "ghp_0123456789abcdefghij0123456789abcd"
    with EngineProbe(tmp_path / "probe") as probe:
        mission_id, job_id = _seed_mission_with_job(
            probe,
            "conv-i1-cli",
            objective="Revisa calidad del modulo",
            job_status="blocked",
            mission_status="blocked",
        )
        scope_store = ConversationScopeStore(probe.data_root)
        runtime_dir = scope_store.conversation_dir("conv-i1-cli").resolve() / "runtime"
        job_store = JobStore(runtime_dir / "jobs")
        ledger = ToolEvidenceLedger.for_data_dir(runtime_dir)
        runtime = AgentRuntime(
            job_store=job_store,
            project_root=probe.project,
            executor=JobExecutor(),
            data_dir=runtime_dir,
        )
        runtime.executor.action_executor = SimpleNamespace(
            tool_evidence_ledger=ledger, patcher=None, tool_registry=None
        )
        runtime.model_caller = _ScriptedModelCaller(
            [
                json.dumps(
                    {
                        "summary": f"Hallazgo en C:/Users/Private/secret.py con {secret}",
                        "findings": [f"token={secret}"],
                        "artifact_refs": ["src/app.py"],
                        "tools_used": [],
                        "delivery_state": "delivered",
                    }
                )
            ]
        )
        outcome = runtime.run_subagents_for_job(job_id, roles=("reviewer",))
        assert outcome is not None
        dlg_id = outcome["delegation_id"]
        task_id = outcome["results"][0]["task_id"]
        runtime.review_subagent_delivery(
            job_id,
            dlg_id,
            task_id,
            {"R1": {"verdict": "rejected", "reason": "Falta cobertura de borde"}},
            actor="parent",
        )

        # nexo missions show --json
        code, out, err = _run_missions_cli(
            ["missions", "show", mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        shown = json.loads(out)
        assert shown["schema"] == "nexo.missions/1"
        subagents = shown["subagents"]
        assert subagents["kind"] == "subagents"
        assert subagents["available"] is True
        row = subagents["rows"][0]
        assert set(row) == {"task_id", "role", "state", "summary", "proposed_patch"}
        assert row["state"] == "failed"  # parent_verdict="rejected" projects closed failed state
        assert secret not in repr(shown) and "Private" not in repr(shown)
        receipt = shown["delegation_receipts"][0]["tasks"][0]
        assert receipt["parent_verdict"] == "rejected"
        assert receipt["accredited"] is False

        # nexo missions show (text)
        code_txt, out_txt, _ = _run_missions_cli(
            ["missions", "show", mission_id, "--data-root", str(probe.data_root)], capsys
        )
        assert code_txt == 0
        assert "entrega=delivered" in out_txt
        assert "veredicto=rejected" in out_txt
        assert "acreditado=False" in out_txt

        # nexo missions report --json
        code_rep, out_rep, err_rep = _run_missions_cli(
            ["missions", "report", mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code_rep == 0 and err_rep == ""
        reported = json.loads(out_rep)
        content = reported["report"]["content"]
        assert "Subagentes y recibos de delegacion" in content
        assert "veredicto=rejected" in content
        assert secret not in content


def test_e2e_legacy_completed_mission_never_accredited_across_cli_and_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with EngineProbe(tmp_path / "probe-legacy") as probe:
        mission_id, job_id = _seed_mission_with_job(
            probe,
            "conv-i1-legacy",
            objective="Revision historica",
            artifacts={
                "subagent_results": [
                    {
                        "task_id": "sub_legacy_01",
                        "role": "reviewer",
                        "status": "completed",
                        "summary": "Revision historica completada",
                    }
                ]
            },
        )
        code, out, err = _run_missions_cli(
            ["missions", "show", mission_id, "--data-root", str(probe.data_root), "--json"], capsys
        )
        assert code == 0 and err == ""
        shown = json.loads(out)
        assert shown["subagents"]["rows"][0]["state"] == "completed"
        assert "legacy_unaccredited" in shown["subagents"]["rows"][0]["summary"]
        receipt = shown["delegation_receipts"][0]["tasks"][0]
        assert receipt["status"] == "completed"
        assert receipt["parent_verdict"] == "legacy_unaccredited"
        assert receipt["accredited"] is False
        assert receipt["legacy"] is True

        code_rep, out_rep, _ = _run_missions_cli(
            ["missions", "report", mission_id, "--data-root", str(probe.data_root)], capsys
        )
        assert code_rep == 0
        assert "legacy_unaccredited" in out_rep
        assert "acreditado=False" in out_rep

        # ReportGenerator also preserves non-accreditation on disk
        scope_store = ConversationScopeStore(probe.data_root)
        runtime_dir = scope_store.conversation_dir("conv-i1-legacy").resolve() / "runtime"
        job_store = JobStore(runtime_dir / "jobs")
        reopened_job = job_store.get(job_id)
        report_md = ReportGenerator(data_dir=runtime_dir, workflow_store=None).generate_mission_report(reopened_job)
        md_text = report_md.read_text(encoding="utf-8")
        assert "legacy_unaccredited" in md_text
        assert "acreditado=False" in md_text
        report_json = json.loads((report_md.parent / "report.json").read_text(encoding="utf-8"))
        assert report_json["subagent_receipts"][0]["tasks"][0]["accredited"] is False
        assert report_json["subagent_receipts"][0]["tasks"][0]["parent_verdict"] == "legacy_unaccredited"
