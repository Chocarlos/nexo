"""MissionExtras through the registered bridge and real conversation stores."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexo.bridge.handlers import mission_extras as handler
from nexo.bridge.mission_extras import MAX_ROWS
from nexo.commands import proc_commands
from nexo.core import ChatbotEngine
from nexo.patch_record import PatchRecord
from tests.test_bridge_graph import _Client


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        (root / ".git").mkdir(exist_ok=True)
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    value = _Client(tmp_path, engine_factory=factory)
    yield value
    for engine in value.engines.values():
        manager = proc_commands._MANAGERS.pop(id(engine.shell_runner), None)
        if manager:
            manager.stop_all()
    value.mux.close()


def snapshot(client, kind, **args):
    result = client.call(kind, **args)[-1]
    assert result["type"] == "mission.extras.snapshot", result
    assert result["conversation_id"] == "a" and result["id"] == "request"
    return result["extras"]


def test_registered_feature_and_empty_views_do_not_start_or_allocate_processes(client):
    assert handler.features(client.mux._request_handlers) == {"mission_extras": 1, "process_output": 1}
    assert handler.features({}) == {}
    for kind, expected in (
        ("mission.subagents.get", "subagents"),
        ("proc.list", "processes"),
        ("patch.list", "patches"),
    ):
        data = snapshot(client, kind)
        assert data["kind"] == expected and data["rows"] == [] and data["available"]
    assert id(client.engines["a"].shell_runner) not in proc_commands._MANAGERS


@pytest.mark.parametrize("status", ["pending", "running", "completed", "blocked", "failed", "cancelled", "alien"])
def test_subagent_results_keep_runtime_states_and_staged_patches(client, status):
    snapshot(client, "mission.subagents.get")
    runtime = client.engines["a"].agent_runtime
    secret = "sk-" + "aB12" * 12
    job = runtime.create_job(
        kind="task",
        objective="review",
        input_query="review",
        artifacts={
            "subagent_results": [
                {
                    "task_id": "sub_1",
                    "role": "review",
                    "status": status,
                    "summary": f"api_key={secret}\nC:/Users/Private/file.txt",
                }
            ],
            "subagent_proposed_patches": [{"task_id": "sub_1", "patch": {"content": "DO_NOT_EXPOSE"}}],
        },
    )
    data = snapshot(client, "mission.subagents.get")
    assert data["job_id"] == job.job_id
    assert data["rows"][0]["state"] == (status if status != "alien" else "unknown")
    assert data["rows"][0]["proposed_patch"] is True
    assert secret not in repr(data) and "Private" not in repr(data) and "DO_NOT_EXPOSE" not in repr(data)


def test_subagents_bound_rows_and_reject_foreign_mission_and_extra_authority(client):
    snapshot(client, "mission.subagents.get")
    client.engines["a"].agent_runtime.create_job(
        kind="task",
        objective="review",
        input_query="review",
        artifacts={
            "subagent_results": [
                {"task_id": f"sub_{i}", "role": "review", "status": "completed", "summary": "x" * 2000}
                for i in range(100)
            ],
        },
    )
    data = snapshot(client, "mission.subagents.get")
    assert len(data["rows"]) == MAX_ROWS and data["truncated"]
    assert len(data["rows"][0]["summary"]) == 600
    for kind, args in (
        ("mission.subagents.get", {"mission_id": "mission_other"}),
        ("mission.subagents.get", {"job_id": "foreign"}),
        ("proc.list", {"approved": True}),
        ("patch.list", {"path": "../"}),
    ):
        result = client.call(kind, **args)[-1]
        assert result["type"] == "error" and result["conversation_id"] == "a" and result["id"] == "request"


def test_process_view_reads_the_same_manager_as_proc_command_and_no_other_runner(client):
    snapshot(client, "proc.list")
    engine = client.engines["a"]
    context = SimpleNamespace(shell_runner=engine.shell_runner, project_context=engine.project_context)
    manager = proc_commands._manager_for(context)
    assert manager is not None
    managed = manager.start("python --version")
    managed.reader.join(timeout=5)
    data = snapshot(client, "proc.list")
    assert len(data["rows"]) == 1
    assert data["rows"][0] == {
        "id": managed.proc_id,
        "command": managed.command,
        "state": "exited",
        "exit_code": 0,
        "log_tail": data["rows"][0]["log_tail"],
    }
    assert "Python" in data["rows"][0]["log_tail"]
    assert "log_file" not in repr(data)
    with patch.dict(
        proc_commands._MANAGERS, {12345: SimpleNamespace(list=lambda: [{"proc_id": "FOREIGN"}])}, clear=True
    ):
        assert snapshot(client, "proc.list")["rows"] == []


@pytest.mark.parametrize("state,code", [("running", None), ("exited", 0), ("failed", 3), ("cancelled", -9)])
def test_process_terminal_states_and_command_redaction(client, state, code):
    snapshot(client, "proc.list")
    runner = client.engines["a"].shell_runner
    rows = [{"proc_id": "proc_1", "command": "python C:/Users/Private/script.py", "status": state, "returncode": code}]
    with patch.dict(proc_commands._MANAGERS, {id(runner): SimpleNamespace(list=lambda: rows)}):
        data = snapshot(client, "proc.list")
    assert data["rows"][0]["state"] == state and data["rows"][0]["exit_code"] == code
    assert "Private" not in repr(data)


def test_patch_view_only_exposes_observed_records_and_retains_failed_rollback(client):
    snapshot(client, "patch.list")
    engine = client.engines["a"]
    record = PatchRecord.create(
        mission_id="m", affected_paths=("a.py", "b.py"), pre_patch_hash={}, post_patch_hash={}, risk_class="FILE_WRITE"
    )
    record = record.with_validation("FAIL").with_rollback(status="rollback_failed", reason="x")
    engine.patcher.record_store.record(record)
    foreign = PatchRecord.create(
        mission_id="other",
        affected_paths=("DO_NOT_EXPOSE",),
        pre_patch_hash={},
        post_patch_hash={},
        risk_class="FILE_WRITE",
    )
    engine.patcher.record_store.record(foreign)
    session = client.mux._sessions["a"]
    with patch.object(session, "observed_patches", return_value=((record.patch_id, "t", {}),)):
        data = snapshot(client, "patch.list")
    assert data["rows"] == [
        {
            "patch_id": record.patch_id,
            "applied_at": record.timestamp,
            "file_count": 2,
            "validation": "failed",
            "rollback_status": "rollback_failed",
        }
    ]
    assert foreign.patch_id not in repr(data) and "DO_NOT_EXPOSE" not in repr(data)
    assert "a.py" not in repr(data) and "pre_patch_hash" not in repr(data)


def test_corrupt_sources_report_unavailable_without_mutation(client):
    snapshot(client, "mission.subagents.get")
    engine = client.engines["a"]
    engine.agent_runtime.create_job(
        kind="task", objective="review", input_query="review", artifacts={"subagent_results": "corrupt"}
    )
    data = snapshot(client, "mission.subagents.get")
    assert not data["available"] and data["reason"] == "invalid_records"


def test_transport_errors_never_expose_personal_source_paths(client):
    snapshot(client, "mission.subagents.get")
    engine = client.engines["a"]
    with patch.object(engine.agent_runtime, "list_jobs", side_effect=OSError("C:/Users/PRIVATE/jobs.json")):
        result = client.call("mission.subagents.get")[-1]
    assert result["type"] == "error" and result["id"] == "request"
    assert "PRIVATE" not in repr(result)


def test_missing_services_and_truncated_job_search_are_explicit():
    from nexo.bridge import mission_extras

    session = SimpleNamespace(engine=SimpleNamespace(), observed_patches=lambda: ())
    for reader in (mission_extras.subagents, mission_extras.processes, mission_extras.patches):
        assert reader(session)["available"] is False
    jobs = [SimpleNamespace(updated_at=str(index), artifacts={}) for index in range(101)]
    session.engine.agent_runtime = SimpleNamespace(list_jobs=lambda: jobs)
    result = mission_extras.subagents(session)
    assert result["rows"] == [] and result["truncated"] is True


def test_selected_live_mission_limits_subagents_to_its_linked_job(client):
    snapshot(client, "mission.subagents.get")
    engine = client.engines["a"]
    mission_id = "mission_0123456789ab"
    engine.agent_runtime.create_job(
        kind="task",
        objective="review",
        input_query="review",
        artifacts={
            "mission_id": mission_id,
            "subagent_results": [None, {"task_id": "sub_owned", "role": "review", "status": "blocked"}],
        },
    )
    session = client.mux._sessions["a"]
    with patch.object(session, "live_mission", return_value={"mission_id": mission_id}):
        result = snapshot(client, "mission.subagents.get", mission_id=mission_id)
    assert result["rows"][0]["task_id"] == "sub_owned"
    assert result["reason"] == "some_records_unavailable"
    assert client.call("mission.subagents.get", mission_id=17)[-1]["type"] == "error"


@pytest.mark.parametrize("validation,expected", [("PASS", "passed"), ("pending", "pending"), ("alien", "unknown")])
def test_patch_validation_and_unknown_rollback_are_not_success_claims(client, validation, expected):
    from dataclasses import replace

    snapshot(client, "patch.list")
    engine = client.engines["a"]
    record = PatchRecord.create(
        mission_id="m", affected_paths=("a.py",), pre_patch_hash={}, post_patch_hash={}, risk_class="FILE_WRITE"
    )
    record = replace(record.with_validation(validation), rollback_status="alien")
    engine.patcher.record_store.record(record)
    with patch.object(client.mux._sessions["a"], "observed_patches", return_value=((record.patch_id, "t", {}),)):
        result = snapshot(client, "patch.list")
    assert result["rows"][0]["validation"] == expected
    assert result["rows"][0]["rollback_status"] == "unknown"


def test_unreadable_patch_record_is_partial_and_caps_processes(client):
    snapshot(client, "patch.list")
    session = client.mux._sessions["a"]
    store = client.engines["a"].patcher.record_store
    with (
        patch.object(session, "observed_patches", return_value=(("missing", "t", {}),)),
        patch.object(store, "get", side_effect=ValueError("corrupt")),
    ):
        result = snapshot(client, "patch.list")
    assert result["rows"] == [] and result["reason"] == "some_records_unavailable"
    runner = client.engines["a"].shell_runner
    rows = [{"proc_id": str(i), "command": "python", "status": "alien", "returncode": True} for i in range(25)]
    with patch.dict(proc_commands._MANAGERS, {id(runner): SimpleNamespace(list=lambda: rows)}):
        result = snapshot(client, "proc.list")
    assert result["truncated"] and len(result["rows"]) == MAX_ROWS
    assert result["rows"][0]["state"] == "unknown" and result["rows"][0]["exit_code"] is None
