import time
from dataclasses import replace
from types import SimpleNamespace

from nexo.agent_runtime import AgentRuntime
from nexo.bridge.mission_conductor import MissionConductor
from nexo.commands.mission_commands import handle_resume_command
from nexo.runtime.storage import JobStore


class Executor:
    def __init__(self):

        self.executed = []

    def execute(self, job):

        self.executed.append(job.job_id)

        return replace(job, status="completed", final_result="verified fixture")


def wait_for(predicate):

    deadline = time.monotonic() + 10

    while time.monotonic() < deadline:
        if predicate():
            return

        time.sleep(0.01)

    assert predicate()


def test_requested_conductor_never_executes_other_queued_jobs(tmp_path, monkeypatch):

    monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR", raising=False)

    executor = Executor()

    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=executor)

    chosen = runtime.create_job(kind="task", objective="chosen", input_query="x")

    other = runtime.create_job(kind="task", objective="other", input_query="x", priority=100)

    driver = MissionConductor(enabled=True, job_id=chosen.job_id)

    assert driver.retain(runtime)

    try:
        driver.request_tick()

        wait_for(lambda: runtime.get_job(chosen.job_id).status == "completed")

        assert runtime.get_job(other.job_id).status == "queued"

        assert executor.executed == [chosen.job_id]

    finally:
        driver.close()


def test_user_resume_preserves_approvals_and_rejects_terminal_states(tmp_path):

    runtime = AgentRuntime(job_store=JobStore(tmp_path / "jobs"), executor=Executor())

    job = runtime.create_job(kind="task", objective="resume", input_query="x")

    context = SimpleNamespace(agent_runtime=runtime)

    for status in ["completed", "failed", "cancelled", "awaiting_approval", "awaiting_user_decision"]:
        runtime.job_store.save(replace(job, status=status))

        result = handle_resume_command(f"/resume {job.job_id}", context)

        assert "No pude reanudar" in result.user_message

        assert runtime.get_job(job.job_id).status == status

    runtime.job_store.save(replace(job, status="blocked"))

    result = handle_resume_command(f"/resume {job.job_id}", context)

    assert "Mision reanudada" in result.user_message and runtime.get_job(job.job_id).status == "running"

    assert handle_resume_command("/resume", context).user_message == "Uso: /resume <job_id>"


def test_real_mission_resume_wiring_job_scope_and_readback(tmp_path, monkeypatch):

    from nexo.bridge.mission_projection import MissionTracker
    from nexo.core import ChatbotEngine
    from tests.test_bridge_graph import _Client
    from tests.test_bridge_missions import INTENT

    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):

        root.mkdir(parents=True, exist_ok=True)

        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "state",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    client = _Client(tmp_path / "wire", engine_factory=factory)

    try:
        client.call("mission.list")

        engine = client.engines["a"]

        tracker = MissionTracker(engine, "a", "t1", lambda _: None)

        mission = engine.mission_controller.create_mission("Resume fixture", INTENT)

        tracker.finish()

        runtime = engine.agent_runtime

        job = runtime.create_job(
            kind="task", objective="Resume fixture", input_query="x", artifacts={"mission_id": mission.mission_id}
        )

        runtime.job_store.save(replace(job, status="blocked"))

        executor = Executor()

        runtime.executor = executor

        result = client.call("mission.resume", mission_id=mission.mission_id)[-1]

        assert result["type"] == "mission.resume.result", result

        assert result["job_id"] == job.job_id

        wait_for(lambda: runtime.get_job(job.job_id).status == "completed")

        row = client.call("mission.list")[-1]["catalog"]["missions"][0]

        assert row["status"] == "completed"

        assert client.call("mission.resume", mission_id=mission.mission_id)[-1]["type"] == "error"

        assert client.call("mission.resume", mission_id="mission_ffffffffffff")[-1]["type"] == "error"

    finally:
        client.mux.close()


def test_resumed_mission_accepts_stop_while_executor_is_running(tmp_path, monkeypatch):

    import threading

    from nexo.bridge.mission_projection import MissionTracker
    from nexo.core import ChatbotEngine
    from tests.test_bridge_graph import _Client
    from tests.test_bridge_missions import INTENT

    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    entered, release = threading.Event(), threading.Event()

    class BlockingExecutor:
        def execute(self, job):

            entered.set()

            assert release.wait(10)

            return replace(job, status="completed", final_result="late result")

    def factory(root, conversation):

        root.mkdir(parents=True, exist_ok=True)

        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "state",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    client = _Client(tmp_path / "wire", engine_factory=factory)

    try:
        client.call("mission.list")

        engine = client.engines["a"]

        tracker = MissionTracker(engine, "a", "turn", lambda _: None)

        mission = engine.mission_controller.create_mission("STOP fixture", INTENT)

        tracker.finish()

        runtime = engine.agent_runtime

        job = runtime.create_job(
            kind="task", objective="stop", input_query="x", artifacts={"mission_id": mission.mission_id}
        )

        other = runtime.create_job(kind="task", objective="other", input_query="x")

        runtime.job_store.save(replace(job, status="blocked"))

        runtime.executor = BlockingExecutor()

        assert client.call("mission.resume", mission_id=mission.mission_id)[-1]["type"] == "mission.resume.result"

        assert entered.wait(5)
        running = client.call("mission.list")[-1]["catalog"]["missions"][0]
        assert running["status"] == "executing" and running["active"]
        from nexo.bridge.mission_catalog import _load
        from nexo.bridge.mission_projection import read_index

        stale = {"mission_id": mission.mission_id, "status": "blocked"}
        refreshed = _load(engine, "a", read_index(engine, "a")[0], stale, frozenset({job.job_id}))
        assert refreshed["status"] == "executing" and refreshed["active"]

        result = client.call("mission.cancel", mission_id=mission.mission_id)[-1]

        assert result["type"] == "mission.cancel.result", result

        assert result["job_id"] == job.job_id and result["status"] == "cancel_requested"

        assert client.call("mission.cancel", mission_id="mission_ffffffffffff")[-1]["type"] == "error"

        release.set()

        wait_for(lambda: runtime.get_job(job.job_id).status == "cancelled")

        assert runtime.get_job(other.job_id).status == "queued"

        assert client.call("mission.cancel", mission_id=mission.mission_id)[-1]["type"] == "error"

    finally:
        release.set()

        client.mux.close()
