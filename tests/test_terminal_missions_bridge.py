"""Regresiones S11 para la fuente compartida y sus emisiones, sin mock del bridge."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nexo.bridge.mission_projection import MissionTracker
from nexo.core import ChatbotEngine
from nexo.event_bus import AgentEvent
from tests.test_bridge_graph import _Client
from tests.test_bridge_missions import INTENT, client  # noqa: F401 - fixture real


@pytest.mark.parametrize("state", ["cancelled", "failed", "blocked", "awaiting_approval", "awaiting_user_decision"])
def test_persisted_job_boundary_wins_over_stale_mission_and_live_cache(client: Any, state: str) -> None:
    client.call("mission.get")
    engine = client.engines["a"]
    tracker = MissionTracker(engine, "a", "s11", lambda _: None)
    mission = engine.mission_controller.create_mission("S11 boundary", INTENT)
    job = engine.agent_runtime.create_job(
        kind="task", objective="S11", input_query="S11", artifacts={"mission_id": mission.mission_id}
    )
    engine.agent_runtime.job_store.save(replace(job, status=state))
    tracker.finish()
    wanted = "blocked" if state == "awaiting_user_decision" else state
    assert client.call("mission.get")[-1]["mission"]["status"] == wanted
    assert client.call("mission.list")[-1]["catalog"]["missions"][0]["status"] == wanted
    report = client.call("mission.report.get", mission_id=mission.mission_id)[-1]["report"]["content"]
    assert f"## status\n{wanted}\n" in report
    # Un cache vivo anterior tampoco tapa el estado durable.
    from nexo.bridge.mission_catalog import _load
    from nexo.bridge.mission_projection import read_index

    live = {"mission_id": mission.mission_id, "status": "executing", "active": True}
    refreshed = _load(engine, "a", read_index(engine, "a")[0], live)
    assert refreshed is not None and refreshed["status"] == wanted


def test_cancelled_projection_survives_new_engine_and_observer_is_removed(client: Any, tmp_path: Any) -> None:
    client.call("mission.get")
    engine = client.engines["a"]
    scope = engine.conversation_scope
    store = engine.conversation_scope_store
    tracker = MissionTracker(engine, "a", "s11", lambda _: None)
    mission = engine.mission_controller.create_mission("S11 cancel restart", INTENT)
    tracker.finish()
    job = engine.agent_runtime.create_job(
        kind="task", objective="S11", input_query="S11", artifacts={"mission_id": mission.mission_id}
    )
    engine.agent_runtime.job_store.save(replace(job, status="blocked"))
    observer = client.mux._sessions["a"]._mission_events
    assert client.call("mission.cancel", mission_id=mission.mission_id)[-1]["status"] == "cancelled"
    client.mux.close()
    assert observer.closed and observer.on_event not in engine.event_bus._subscribers.get("*", [])

    def factory(_root: Any, conversation: str) -> Any:
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=store.data_root,
            primary_working_directory=scope.primary_working_directory,
            open_as_project=True,
            resume_jobs=False,
        )

    restarted = _Client(tmp_path / "restart", engine_factory=factory)
    try:
        assert restarted.call("mission.get")[-1]["mission"]["status"] == "cancelled"
        assert restarted.call("mission.list")[-1]["catalog"]["missions"][0]["status"] == "cancelled"
    finally:
        restarted.mux.close()


def test_closed_observer_and_unowned_jobs_emit_nothing(client: Any) -> None:
    client.call("mission.get")
    session = client.mux._sessions["a"]
    observer = session._mission_events
    job = session.engine.agent_runtime.create_job(kind="task", objective="S11 unrelated", input_query="x")
    client.events.clear()
    observer.on_event(AgentEvent(event_type="job_cancelled", source="s11", job_id=job.job_id))
    observer.flush()
    assert not [e for e in client.events if e["type"] == "mission.snapshot"]
    observer.close()
    observer.on_event(AgentEvent(event_type="job_state_changed", source="s11", job_id=job.job_id))
    observer.flush()
    assert not observer.jobs and observer.timer is None
