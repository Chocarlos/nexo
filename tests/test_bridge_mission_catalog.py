from __future__ import annotations

import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from nexo.autonomy import AgentMission
from nexo.bridge.mission_catalog import mission_catalog, mission_report
from nexo.bridge.mission_projection import remember
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore


@pytest.fixture
def missions(tmp_path):
    store = ConversationScopeStore(tmp_path / "data")
    catalog = ConversationCatalog(store)
    engine = SimpleNamespace(conversation_scope_store=store, agent_runtime=None)
    records = {}
    for index, name in enumerate(("alpha", "beta")):
        catalog.create(name, title=f"Conversacion {name}")
        directory = store.conversation_dir(name) / "runtime" / "missions"
        directory.mkdir(parents=True)
        mission = AgentMission(
            mission_id=f"mission_{index:012x}",
            objective=f"Objetivo {name}",
            original_user_input="No debe aparecer en informes",
            status="completed" if index == 0 else "executing",
            final_summary="Resultado acreditado" if index == 0 else "",
        )
        (directory / f"{mission.mission_id}.json").write_text(json.dumps(asdict(mission)), encoding="utf-8")
        remember(engine, name, mission.mission_id, f"turn-{name}", directory)
        records[name] = mission
    return engine, records


def test_catalog_includes_known_conversations_and_paginates_without_creating_engines(missions):
    engine, _ = missions
    first = mission_catalog(engine, limit=1)
    second = mission_catalog(engine, offset=first["next_offset"], limit=1)
    rows = first["missions"] + second["missions"]
    assert {row["conversation_id"] for row in rows} == {"alpha", "beta"}
    assert second["next_offset"] is None
    assert not first["truncated"]
    assert next(row for row in rows if row["conversation_id"] == "beta")["status"] == "interrupted"


def test_catalog_keeps_a_live_mission_active(missions):
    engine, records = missions
    live = {
        "mission_id": records["beta"].mission_id,
        "goal": "Viva",
        "status": "executing",
        "active": True,
        "updated_at": "now",
    }
    session = SimpleNamespace(conversation_id="beta", engine=engine, live_mission=lambda: live)
    row = next(row for row in mission_catalog(engine, (session,))["missions"] if row["conversation_id"] == "beta")
    assert row["active"] and row["status"] == "executing"


@pytest.mark.parametrize("args", [{"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 51}, {"limit": True}])
def test_catalog_rejects_unbounded_or_boolean_pagination(missions, args):
    with pytest.raises(ValueError):
        mission_catalog(missions[0], **args)


def test_report_is_redacted_and_bound_to_the_owning_conversation(missions):
    engine, records = missions
    mission_id = records["alpha"].mission_id
    report = mission_report(engine, "alpha", mission_id)
    assert report["filename"] == f"nexo-mission-{mission_id}.md"
    assert "Resultado acreditado" in report["content"]
    assert "No debe aparecer" not in report["content"]
    assert "registro completo" in report["content"]
    assert report["truncated"] is False
    with pytest.raises(ValueError, match="no pertenece"):
        mission_report(engine, "beta", mission_id)


def test_catalog_skips_missing_corrupt_and_outside_root_missions(missions, tmp_path):
    engine, records = missions
    outside = tmp_path / "outside"
    outside.mkdir()
    mission_id = records["alpha"].mission_id
    (outside / f"{mission_id}.json").write_text(json.dumps(asdict(records["alpha"])), encoding="utf-8")
    remember(engine, "alpha", mission_id, "outside", outside)
    beta_path = (
        engine.conversation_scope_store.conversation_dir("beta")
        / "runtime"
        / "missions"
        / f"{records['beta'].mission_id}.json"
    )
    beta_path.write_text("{invalid", encoding="utf-8")
    assert mission_catalog(engine)["missions"] == []
    with pytest.raises(ValueError, match="no esta disponible"):
        mission_report(engine, "alpha", mission_id)


def test_report_redacts_secret_in_a_live_projection(missions):
    engine, records = missions
    mission_id = records["alpha"].mission_id
    secret = "sk-" + "X" * 48
    projection = {"mission_id": mission_id, "goal": f"api_key={secret}", "status": "blocked"}
    report = mission_report(engine, "alpha", mission_id, projection)
    assert secret not in report["content"]


def test_report_checks_membership_even_when_live_data_is_available(missions):
    engine, records = missions
    with pytest.raises(ValueError, match="no pertenece"):
        mission_report(engine, "alpha", records["beta"].mission_id, {"mission_id": records["beta"].mission_id})


def test_bridge_lists_and_exports_a_real_mission_through_the_registry(tmp_path, monkeypatch):
    """mission.list/mission.report.get por el multiplexor, con engine y MissionController reales."""

    from nexo.bridge.mission_projection import MissionTracker
    from nexo.core import ChatbotEngine
    from tests.test_bridge_graph import _Client
    from tests.test_bridge_missions import INTENT

    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")

    def factory(root, conversation):
        root.mkdir(exist_ok=True)
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )

    client = _Client(tmp_path, engine_factory=factory)
    try:
        assert client.call("mission.list")[-1]["catalog"] == {"missions": [], "next_offset": None, "truncated": False}
        engine = client.engines["a"]
        tracker = MissionTracker(engine, "a", "t1", lambda _event: None)
        mission = engine.mission_controller.create_mission("Mision exportable", INTENT)
        tracker.finish()
        listed = client.call("mission.list", offset=0, limit=5)[-1]
        assert listed["type"] == "mission.catalog", listed
        [row] = listed["catalog"]["missions"]
        assert row["mission_id"] == mission.mission_id and row["conversation_id"] == "a"
        assert row["status"] == "interrupted" and row["active"] is False
        report = client.call("mission.report.get", mission_id=mission.mission_id)[-1]
        assert report["type"] == "mission.report", report
        assert report["report"]["filename"] == f"nexo-mission-{mission.mission_id}.md"
        assert "Mision exportable" in report["report"]["content"]
        for kind, args in (
            ("mission.report.get", {"mission_id": "mission_ffffffffffff"}),
            ("mission.report.get", {"mission_id": mission.mission_id, "path": "/"}),
            ("mission.list", {"limit": 51}),
            ("mission.list", {"offset": True}),
        ):
            assert client.call(kind, **args)[-1]["type"] == "error", (kind, args)
    finally:
        client.mux.close()
