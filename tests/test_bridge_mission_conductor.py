from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

from nexo.bridge.mission_conductor import (
    MissionConductor,
    acquire_project_conductor,
    release_project_conductor,
)
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.conversation_scope import ConversationScope


class _Job:
    def __init__(self, status: str = "queued") -> None:
        self.status = status


class _Runtime:
    def __init__(self, *, slow: bool = False) -> None:
        self.jobs = [_Job()]
        self.slow = slow
        self.started = threading.Event()
        self.release_tick = threading.Event()
        self.ticks = 0

    def list_jobs(self):
        return tuple(self.jobs)

    def tick(self):
        self.ticks += 1
        self.started.set()
        if self.slow:
            self.release_tick.wait(2)
        self.jobs[0].status = "completed"


def _wait_for(predicate, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_job_advances_when_enabled_and_does_not_when_disabled() -> None:
    runtime = _Runtime()
    conductor = MissionConductor(name="enabled-test", enabled=True)
    assert conductor.retain(runtime)
    assert _wait_for(lambda: runtime.jobs[0].status == "completed")
    conductor.close()

    untouched = _Runtime()
    disabled = MissionConductor(name="disabled-test", enabled=False)
    assert not disabled.retain(untouched)
    time.sleep(0.05)
    assert untouched.jobs[0].status == "queued"
    assert untouched.ticks == 0
    disabled.close()


def test_ticks_coalesce_and_reader_request_returns_while_tick_is_slow() -> None:
    runtime = _Runtime(slow=True)
    conductor = MissionConductor(name="coalesce-test", enabled=True)
    conductor.retain(runtime)
    assert runtime.started.wait(1)
    before = time.monotonic()
    for _ in range(20):
        conductor.request_tick()
    assert time.monotonic() - before < 0.1
    runtime.release_tick.set()
    assert _wait_for(lambda: runtime.jobs[0].status == "completed")
    conductor.close()
    assert runtime.ticks == 1


def test_close_during_tick_is_bounded_and_leaves_no_worker_once_tick_finishes() -> None:
    runtime = _Runtime(slow=True)
    conductor = MissionConductor(name="close-test", enabled=True)
    conductor.retain(runtime)
    assert runtime.started.wait(1)
    before = time.monotonic()
    conductor.close(timeout=0.05)
    assert time.monotonic() - before < 0.25
    runtime.release_tick.set()
    assert _wait_for(lambda: not any(t.name == "nexo-bridge-missions-close-test" for t in threading.enumerate()))


def test_idle_conductor_does_not_tick_terminal_jobs() -> None:
    runtime = _Runtime()
    runtime.jobs[0].status = "completed"
    conductor = MissionConductor(name="idle-test", enabled=True)
    conductor.retain(runtime)
    time.sleep(0.35)
    conductor.close()
    assert runtime.ticks == 0


def test_tick_exceptions_are_logged_and_back_off(caplog) -> None:
    class FailingRuntime(_Runtime):
        def tick(self):
            self.ticks += 1
            self.started.set()
            raise RuntimeError("failure detail")

    runtime = FailingRuntime()
    conductor = MissionConductor(name="backoff-test", enabled=True)
    assert conductor.retain(runtime)
    assert runtime.started.wait(1)
    time.sleep(0.35)
    conductor.close()
    assert runtime.ticks == 1
    assert "tick de misiones del bridge fallo: RuntimeError" in caplog.text
    assert "failure detail" not in caplog.text


def test_conversations_in_one_project_share_a_conductor(monkeypatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    first_runtime = _Runtime()
    second_runtime = _Runtime()
    first = acquire_project_conductor("shared-project-test", first_runtime)
    second = acquire_project_conductor("shared-project-test", second_runtime)
    assert first is not None and first is second
    release_project_conductor("shared-project-test", first_runtime, first)
    assert second.active
    release_project_conductor("shared-project-test", second_runtime, second)


def test_shared_runtime_remains_registered_until_last_session_releases(monkeypatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    runtime = _Runtime()
    first = acquire_project_conductor("shared-runtime-test", runtime)
    second = acquire_project_conductor("shared-runtime-test", runtime)
    assert first is not None and first is second
    release_project_conductor("shared-runtime-test", runtime, first)
    assert first.active
    assert _wait_for(lambda: runtime.jobs[0].status == "completed")
    release_project_conductor("shared-runtime-test", runtime, second)


def test_closed_conductor_is_replaced_after_bounded_close(monkeypatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")

    class BlockingRuntime(_Runtime):
        def tick(self):
            self.ticks += 1
            self.started.set()
            self.release_tick.wait()

    runtime = BlockingRuntime()
    old = acquire_project_conductor("reopen-after-close-test", runtime)
    assert old is not None and runtime.started.wait(1)
    release_project_conductor("reopen-after-close-test", runtime, old)
    assert any(t.name == "nexo-bridge-missions-reopen-after-close-test" for t in threading.enumerate())
    assert acquire_project_conductor("reopen-after-close-test", runtime) is None
    runtime.release_tick.set()
    assert _wait_for(
        lambda: not any(t.name == "nexo-bridge-missions-reopen-after-close-test" for t in threading.enumerate())
    )
    new = acquire_project_conductor("reopen-after-close-test", runtime)
    assert new is not None and new is not old
    release_project_conductor("reopen-after-close-test", runtime, new)


def test_ready_announces_missions_only_when_opted_in(monkeypatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    runtime = _Runtime()
    runtime.jobs[0].status = "completed"

    class Engine:
        def __init__(self) -> None:
            self.conversation_scope = ConversationScope("ready-project", Path.cwd())
            self.agent_runtime = runtime
            self.project_context = SimpleNamespace(profile=SimpleNamespace(project_id="ready-project"))
            self.event_bus = None

        def close(self) -> None:
            pass

    emitted: list[dict] = []
    mux = BridgeMultiplexer(lambda _: Engine(), emitted.append, initial_conversation_id="ready-project")
    try:
        mux.handle({"type": "hello"})
        ready = next(event for event in emitted if event["type"] == "ready")
        assert ready["capabilities"]["features"] == {
            "turn_outcome": 1,
            "turn_details": 1,
            "mission_mode": 1,
            "mission_mode_limits": 1,
            "turn_routing": 1,
            "approvals": 1,
            "missions": 1,
            "code_graph": 1,
            "response_modes": 1,
            "project_cloud_policy": 1,
            "isolation_settings": 1,
            "review": 1,
            "missions_view": 1,
            "mission_catalog": 1,
            "mission_extras": 1,
            "process_output": 1,
            "memory_view": 1,
            "history_view": 1,
            "observability_view": 1,
            "library_view": 1,
            "library_actions": 1,
            "diagnostics_view": 1,
            "diagnostics_actions": 1,
            "model_management": 1,
            "release_channel": 1,
            "memory_actions": 1,
            "mission_controls": 1,
            "plugin_management": 1,
            "approval_controls": 1,
        }
    finally:
        mux.close()

    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "off")
    emitted.clear()
    disabled = BridgeMultiplexer(lambda _: Engine(), emitted.append, initial_conversation_id="ready-project")
    try:
        disabled.handle({"type": "hello"})
        ready = next(event for event in emitted if event["type"] == "ready")
        assert ready["capabilities"]["features"] == {
            "turn_outcome": 1,
            "turn_details": 1,
            "mission_mode": 1,
            "mission_mode_limits": 1,
            "turn_routing": 1,
            "approvals": 1,
            "code_graph": 1,
            "response_modes": 1,
            "project_cloud_policy": 1,
            "isolation_settings": 1,
            "review": 1,
            "missions_view": 1,
            "mission_catalog": 1,
            "memory_view": 1,
            "mission_extras": 1,
            "process_output": 1,
            "history_view": 1,
            "observability_view": 1,
            "library_view": 1,
            "library_actions": 1,
            "diagnostics_view": 1,
            "diagnostics_actions": 1,
            "model_management": 1,
            "release_channel": 1,
            "memory_actions": 1,
            "mission_controls": 1,
            "plugin_management": 1,
            "approval_controls": 1,
        }
    finally:
        disabled.close()


def test_slow_tick_does_not_block_bridge_reader(monkeypatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    runtime = _Runtime(slow=True)
    engine = SimpleNamespace(
        conversation_scope=ConversationScope("slow-reader-project", Path.cwd()),
        agent_runtime=runtime,
        project_context=SimpleNamespace(profile=SimpleNamespace(project_id="slow-reader-project")),
        event_bus=None,
        close=lambda: None,
    )
    emitted: list[dict] = []
    mux = BridgeMultiplexer(lambda _: engine, emitted.append, initial_conversation_id="slow-reader-project")
    try:
        mux.handle({"type": "hello"})
        assert runtime.started.wait(1)
        before = time.monotonic()
        mux.handle({"type": "hello"})
        assert time.monotonic() - before < 0.1
    finally:
        runtime.release_tick.set()
        mux.close()
