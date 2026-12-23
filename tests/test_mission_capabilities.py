from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pytest

from nexo.agent_actions import AgentAction
from nexo.agent_runtime import JobExecutor, JobStore
from nexo.bridge.session import BridgeSession
from nexo.conversation_scope import PermissionMode
from nexo.core import ChatbotEngine
from nexo.execution_capabilities import capability_scope, current_capabilities
from nexo.jobs import AgentJob
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.runtime.approvals import ApprovalGate
from nexo.shell_runner import PendingAction
from nexo.subagents import SubAgentRunner, SubAgentScheduler, SubAgentTask


@pytest.fixture
def engine(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "target.txt").write_text("original\n")
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def no_network(*args, **kwargs):
        raise AssertionError("No provider is needed by these effect probes")

    monkeypatch.setattr("requests.sessions.Session.request", no_network)
    engine = ChatbotEngine.create_for_conversation(
        conversation_id="modes",
        data_root=tmp_path / "data",
        primary_working_directory=project,
        open_as_project=True,
        resume_jobs=False,
    )
    engine.conversation_scope_store.update(
        "modes", lambda scope: scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    )
    return engine


@pytest.mark.parametrize("mode", ["EXPLORE", "PLAN", "REVIEW"])
def test_explicit_readonly_turn_rejects_tool_write_even_when_approved(engine, monkeypatch, mode):
    target = engine.project_context.profile.root_path / "target.txt"

    def execute_turn(*args, **kwargs):
        result = engine.tool_registry.execute(
            "write_file", path=str(target), content="unauthorized\n", approved=True, _source="turn_prepass"
        )
        assert result.blocked_reason == "mission_mode_read_only"
        assert not result.requires_approval
        return result.status

    monkeypatch.setattr(engine, "_process_turn", execute_turn)
    assert engine.process("Analiza el archivo", mission_mode=mode) == "blocked"
    assert target.read_text() == "original\n"


def test_direct_mutation_patch_and_process_paths_cannot_bypass_readonly(engine, monkeypatch):
    tools = engine.tool_registry
    root = engine.project_context.profile.root_path
    patch = PendingPatch(changes=(ProposedFileChange(path="target.txt", content="patch\n"),))
    pending = engine.shell_runner.prepare_command("python --version")
    assert pending is not None
    with capability_scope("PLAN"):
        result = tools.file_mutation_service.write_file(root / "target.txt", "direct\n", approved=True)
        assert result.status == "blocked"
        assert (
            tools.execute_action_kind("write_file", path="target.txt", content="action\n", approved=True).status
            == "blocked"
        )
        with pytest.raises(PermissionError, match="mission_mode_read_only"):
            engine.patcher.apply(patch)
        with pytest.raises(PermissionError, match="mission_mode_read_only"):
            engine.shell_runner.execute(pending)
        result = tools.run_command_service.run_command(
            [sys.executable, "-c", "from pathlib import Path;Path('escaped.txt').touch()"], approved=True
        )
        assert result.status == "blocked" and result.artifacts["reason"] == "mission_mode_read_only"
        read = tools.execute("read_file", path="target.txt", _source="turn_prepass")
        assert read.status == "ok" and "original" in read.output
    assert not (root / "escaped.txt").exists()
    assert (root / "target.txt").read_text() == "original\n"


def test_concurrent_readonly_and_build_turns_have_independent_authority(engine, monkeypatch):
    rendezvous = threading.Barrier(2)
    root = engine.project_context.profile.root_path

    def execute_turn(*args, **kwargs):
        mode = kwargs["classified_intent"].mission_mode
        rendezvous.wait(timeout=10)
        return engine.tool_registry.execute(
            "write_file", path=str(root / f"{mode}.txt"), content=mode, approved=True, _source="turn_prepass"
        ).status

    monkeypatch.setattr(engine, "_process_turn", execute_turn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reads = pool.submit(engine.process, "Analiza", mission_mode="PLAN")
        writes = pool.submit(engine.process, "Implementa", mission_mode="BUILD")
        assert reads.result(timeout=15) == "blocked"
        assert writes.result(timeout=15) == "ok"
    assert not (root / "PLAN.txt").exists()
    assert (root / "BUILD.txt").read_text() == "BUILD"
    assert current_capabilities().read_only is False


def test_nested_build_and_exception_do_not_expand_or_leak_authority(engine, monkeypatch):
    def execute_turn(*args, **kwargs):
        with capability_scope("BUILD"):
            assert current_capabilities().read_only
        raise RuntimeError("controlled")

    monkeypatch.setattr(engine, "_process_turn", execute_turn)
    with pytest.raises(RuntimeError, match="controlled"):
        engine.process("Analiza", mission_mode="EXPLORE")
    assert current_capabilities().read_only is False
    result = engine.tool_registry.execute(
        "write_file", path="target.txt", content="after\n", approved=True, _source="turn_prepass"
    )
    assert result.status == "ok"


def test_subagent_workers_inherit_parent_capability(engine):
    tasks = tuple(
        SubAgentTask(task_id=f"child-{i}", parent_job_id="parent", role="reviewer", objective="Analyze")
        for i in range(2)
    )
    statuses = []

    def execute(task, _context, _tools):
        with capability_scope("BUILD"):
            result = engine.tool_registry.execute(
                "write_file", path=f"{task.task_id}.txt", content="child", approved=True, _source="turn_prepass"
            )
        statuses.append(result.status)
        return {"summary": result.status}

    with capability_scope("PLAN"):
        results = SubAgentScheduler(SubAgentRunner()).run_all(tasks, execute_fn=execute)
    assert len(results) == 2 and statuses == ["blocked", "blocked"]
    assert not list(engine.project_context.profile.root_path.glob("child-*.txt"))


def test_spawned_job_keeps_parent_restriction_after_context_ends(engine):
    action = AgentAction(action_type="write_file", args={"path": "target.txt", "content": "child\n"})
    with capability_scope("PLAN"):
        job = engine.agent_runtime.create_job(
            kind="build",
            objective="Implementa",
            input_query="Implementa",
            autonomous=True,
            artifacts={"mission_mode": "BUILD", "actions": [action.to_dict()]},
        )
    assert job.artifacts["mission_mode"] == "PLAN"
    assert job.artifacts["execution_read_only"] is True
    restored = engine.agent_runtime.job_store.get(job.job_id)
    result = JobExecutor(action_executor=engine.agent_runtime.executor.action_executor).execute(restored)
    assert result.status == "blocked", result
    assert "mission_mode_read_only" in result.blocked_reason
    assert (engine.project_context.profile.root_path / "target.txt").read_text() == "original\n"


@pytest.mark.parametrize("mode", ["EXPLORE", "PLAN", "REVIEW", "BUILD", "AUTONOMOUS"])
def test_explicit_job_mode_is_not_overridden_by_autonomous_flag(engine, mode):
    job = engine.agent_runtime.create_job(
        kind="analysis",
        objective="Analiza",
        input_query="Analiza",
        autonomous=True,
        artifacts={"mission_mode": mode},
    )
    assert job.artifacts["mission_mode"] == mode
    assert (job.artifacts.get("execution_read_only") is True) == (mode in {"EXPLORE", "PLAN", "REVIEW"})


def test_bridge_chat_reaches_actual_turn_restriction_and_announces_it(engine, monkeypatch):
    events = []
    statuses = []

    def execute_turn(*args, **kwargs):
        result = engine.tool_registry.execute(
            "write_file", path="target.txt", content="bridge\n", approved=True, _source="turn_prepass"
        )
        statuses.append(result.status)
        return result.output

    monkeypatch.setattr(engine, "_process_turn", execute_turn)
    session = BridgeSession(engine, events.append, conversation_id="modes")
    try:
        session.handle({"type": "hello"})
        ready = next(event for event in events if event["type"] == "ready")
        assert ready["capabilities"]["features"]["mission_mode_limits"] == 1
        session.handle(
            {"type": "chat", "id": "mode-turn", "conversation_id": "modes", "text": "Analiza", "mission_mode": "PLAN"}
        )
        session.wait(timeout=10)
        assert statuses == ["blocked"]
        assert not session.is_busy()
        assert (engine.project_context.profile.root_path / "target.txt").read_text() == "original\n"
    finally:
        session.close()


@pytest.mark.parametrize("mode", ["EXPLORE", "PLAN", "REVIEW"])
def test_restored_readonly_job_cannot_write_even_with_file_changes_true(engine, tmp_path, mode):
    target = engine.project_context.profile.root_path / "target.txt"
    action = AgentAction(action_type="write_file", args={"path": str(target), "content": "late\n"})
    job = AgentJob(
        job_id="readonly-job",
        kind="analysis",
        objective="Analiza el archivo",
        input_query="Analiza el archivo",
        status="running",
        autonomous=True,
        artifacts={"mission_mode": mode, "file_changes_enabled": True, "actions": [action.to_dict()]},
    )
    store = JobStore(tmp_path / "jobs")
    store.save(job)
    restored = store.get(job.job_id)
    result = JobExecutor(action_executor=engine.agent_runtime.executor.action_executor).execute(restored)
    assert result.status == "blocked", result
    assert "mission_mode_read_only" in result.blocked_reason
    assert target.read_text() == "original\n"


def test_readonly_patch_proposal_cannot_gain_authority_from_later_approval(engine):
    with capability_scope("PLAN"):
        proposal = PendingPatch(changes=(ProposedFileChange(path="target.txt", content="proposal\n"),))
        serialized = proposal.to_dict()
    restored = PendingPatch.from_dict(serialized)
    assert restored is not None
    restored = restored.with_confirmation(risk_class="FILE_WRITE", confirmation_policy="auto_approve")
    with pytest.raises(PermissionError, match="mission_mode_read_only"):
        engine.patcher.apply(restored)
    assert (engine.project_context.profile.root_path / "target.txt").read_text() == "original\n"
    with capability_scope("BUILD"):
        engine.patcher.apply(restored)
    assert (engine.project_context.profile.root_path / "target.txt").read_text() == "proposal\n"


def test_approved_readonly_plan_preserves_its_limit_in_a_later_turn(engine, monkeypatch):
    from nexo.contracts import PendingPlan

    with capability_scope("PLAN"):
        plan = PendingPlan(original_input="Planifica", effective_query="Implementa", summary="Plan", kind="build")
        serialized = plan.to_dict()
    restored = PendingPlan.from_dict(serialized)
    assert restored is not None
    restored = restored.with_adjustment("Confirmed")

    def attempt_write(_user_input):
        result = engine.tool_registry.execute(
            "write_file", path="target.txt", content="approved plan\n", approved=True, _source="turn_prepass"
        )
        return result.status

    monkeypatch.setattr(engine, "_handle_local_path_input", attempt_write)
    assert engine._process_turn("Implementa", approved_plan=restored) == "blocked"
    assert (engine.project_context.profile.root_path / "target.txt").read_text() == "original\n"
    with capability_scope("BUILD"):
        assert engine._process_turn("Implementa", approved_plan=restored) == "ok"


def test_classified_plan_restricts_its_prepass(engine, monkeypatch):
    from nexo.intent_classifier import classify_for_mission_mode

    intent = classify_for_mission_mode(engine.intent_classifier, "Planifica sin tocar archivos", "PLAN")
    assert intent.mission_mode == "PLAN"

    def attempt_write(_user_input):
        return engine.tool_registry.execute(
            "write_file", path="target.txt", content="prepass\n", approved=True, _source="turn_prepass"
        ).status

    monkeypatch.setattr(engine, "_handle_local_path_input", attempt_write)
    assert engine._process_turn("Planifica sin tocar archivos", classified_intent=intent) == "blocked"
    assert (engine.project_context.profile.root_path / "target.txt").read_text() == "original\n"


def test_prepared_readonly_command_cannot_execute_after_scope_ends(engine):
    root = engine.project_context.profile.root_path
    (root / "mutate.py").write_text("from pathlib import Path\nPath('command-effect.txt').write_text('late')\n")
    with capability_scope("PLAN"):
        pending = engine.shell_runner.prepare_command("python mutate.py")
    pending = PendingAction(**asdict(pending))
    with pytest.raises(PermissionError, match="mission_mode_read_only"):
        engine.shell_runner.execute(pending)
    assert not (root / "command-effect.txt").exists()


def test_approval_of_restored_job_does_not_expand_its_mode(engine, tmp_path):
    action = AgentAction(action_type="write_file", args={"path": "target.txt", "content": "approved\n"})
    job = AgentJob(
        job_id="approval-mode",
        kind="analysis",
        objective="Analyze",
        input_query="Analyze",
        status="running",
        requires_approval=True,
        artifacts={"mission_mode": "PLAN", "actions": [action.to_dict()]},
    )
    executor = JobExecutor(action_executor=engine.agent_runtime.executor.action_executor)
    waiting = executor.execute(job)
    assert waiting.status == "awaiting_approval"
    store = JobStore(tmp_path / "approval-jobs")
    store.save(waiting)
    approved = ApprovalGate().approve(store.get(job.job_id))
    assert approved.status == "running" and not approved.requires_approval
    store.save(approved)
    result = executor.execute(store.get(job.job_id))
    assert result.status == "blocked" and "mission_mode_read_only" in result.blocked_reason
    assert (engine.project_context.profile.root_path / "target.txt").read_text() == "original\n"


@pytest.mark.parametrize("attachment_ids", [(), ("att-qa",)])
def test_autonomous_turn_with_attachments_uses_mission_controller(engine, monkeypatch, attachment_ids):
    calls = []

    def execute_turn(*args, **kwargs):
        calls.append(kwargs)
        return "Revision local terminada sin cambios."

    monkeypatch.setattr(engine, "_process_turn", execute_turn)
    engine.process("Revisa target.txt sin modificarlo", mission_mode="AUTONOMOUS", attachment_ids=attachment_ids)
    assert len(calls) == 1
    assert calls[0].get("mission_id"), "An explicit autonomous turn must create a mission even with attachments"
    assert calls[0].get("attachment_ids", ()) == attachment_ids
    assert calls[0]["classified_intent"].mission_mode == "AUTONOMOUS"


def test_readonly_attachment_turn_keeps_assisted_dispatch(engine, monkeypatch):
    calls = []
    monkeypatch.setattr(engine, "_process_turn", lambda *args, **kwargs: calls.append(kwargs) or "Analizado")
    assert engine.process("Analiza el adjunto", mission_mode="PLAN", attachment_ids=("att-qa",)) == "Analizado"
    assert not calls[0].get("mission_id")
    assert calls[0]["attachment_ids"] == ("att-qa",)
    assert calls[0]["classified_intent"].mission_mode == "PLAN"
