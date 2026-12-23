"""Durable mission outcomes when cooperative execution does not return normally."""

from __future__ import annotations

import pytest

from nexo.autonomy import MissionController, load_mission
from nexo.bridge.session import _TurnCancelled
from nexo.cancellation import OperationCancelled
from nexo.intent_classifier import IntentClassification, IntentKind


@pytest.mark.parametrize("stage", ["context", "executor"])
@pytest.mark.parametrize(
    "failure,expected", [(OperationCancelled, "cancelled"), (_TurnCancelled, "cancelled"), (ValueError, "failed")]
)
def test_aborted_mission_persists_terminal_state_and_rethrows(tmp_path, monkeypatch, stage, failure, expected):
    controller = MissionController(data_dir=tmp_path / "data")
    saved = []
    controller.listeners.append(saved.append)
    intent = IntentClassification(kind=IntentKind.AUTONOMOUS_MISSION, confidence=1.0, mission_mode="AUTONOMOUS")

    def stop(*args):
        raise failure()

    if stage == "context":
        monkeypatch.setattr(controller, "_gather_context", stop)
    with pytest.raises(failure):
        controller.run("Revisa el proyecto local", intent, executor=stop)
    final = saved[-1]
    assert final.status == expected
    assert final.current_phase == expected
    assert not final.objective_completed
    restarted = MissionController(data_dir=controller.data_dir)
    recovered = load_mission(restarted.missions_dir, final.mission_id)
    assert recovered is not None
    assert recovered.status == expected
    assert not recovered.objective_completed
