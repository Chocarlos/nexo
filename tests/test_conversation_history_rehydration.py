"""Conversation traces survive a bridge restart without running another turn."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from nexo.bridge.session import BridgeSession
from nexo.contracts import TaskRuntimeState
from nexo.event_bus import AgentEvent, EventBus
from tests.test_bridge_history_view import _engine
from tests.test_bridge_turn_details import drive
from tests.test_terminal_face_app import _bridge_test_app, _fake_engine, _wait_until


def test_reopened_history_contains_redacted_phases_and_tools(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    engine.event_bus = EventBus()
    secret = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
    count = 0

    def process(text, *, progress_callback, **_kwargs):
        nonlocal count
        count += 1
        engine.session.memory.add("user", text)
        progress_callback(SimpleNamespace(stage="gather", message=f"token={secret}", iteration=1))
        engine.event_bus.emit(
            AgentEvent(
                "tool_evidence_recorded",
                "test",
                {"tool_name": "read_file", "status": "ok", "ok": True},
                ephemeral_payload={
                    "evidence": {
                        "output_excerpt": f"token={secret}",
                        "sanitized_input": {"path": "app.py", "token": secret},
                        "duration_ms": 10,
                    }
                },
            )
        )
        engine.last_task_state = TaskRuntimeState(status="blocked", current_step="validation", loop_iteration=0)
        engine.session.memory.add("assistant", "Respuesta con evidencia.")
        return "Respuesta con evidencia."

    engine.process = process
    old_messages = engine.session.transcript
    old_messages.append({"role": "assistant", "content": "Respuesta anterior sin traza."})
    sent: list[dict] = []
    initial = BridgeSession(engine, sent.append, conversation_id="a")
    try:
        drive(initial, type="chat", text="Consulta")
    finally:
        initial.close()
    turn_id = next(event["turn_id"] for event in sent if event["type"] == "turn.start")
    next_engine = _engine(tmp_path)
    next_engine.process = process
    received: list[dict] = []
    restarted = BridgeSession(next_engine, received.append, conversation_id="a")
    try:
        restarted.handle({"type": "conversation.get", "conversation_id": "a"})
        page = next(event for event in reversed(received) if event["type"] == "conversation.history.page")
        old, user, assistant = page["messages"]
        assert old["content"] == "Respuesta anterior sin traza."
        assert "turn_trace" not in old and "turn_trace" not in user
        trace = assistant["turn_trace"]
        assert trace["turn_id"] == turn_id and trace["status"] == "ok"
        assert trace["outcome"] == "validation_blocked"
        assert trace["recovery_actions"] == ["retry", "view_diagnostic"]
        assert trace["phases"][0]["stage"] == "gather"
        assert trace["tools"][0]["name"] == "read_file"
        assert trace["tools"][0]["target"] == "app.py"
        assert secret not in json.dumps(page)
        assert count == 1
        assert not any(event["type"] in {"tool.result", "turn.start"} for event in received)
    finally:
        restarted.close()


def test_tui_mounts_history_steps_and_tools_without_running_the_engine() -> None:
    from nexo.terminal.widgets.tool_row import ToolRow
    from nexo.terminal.widgets.turn_steps import TurnSteps

    async def pilot_history() -> None:
        engine = _fake_engine()
        app = _bridge_test_app(engine)
        async with app.run_test(size=(120, 36)) as pilot:
            chat = app.shell.chat
            chat.render_history(
                [
                    {
                        "role": "assistant",
                        "content": "Respuesta almacenada.",
                        "turn_trace": {
                            "turn_id": "history-turn",
                            "status": "ok",
                            "started_at": 0,
                            "ended_at": 500,
                            "outcome": "validation_blocked",
                            "recovery_actions": ["retry", "view_diagnostic"],
                            "phases": [{"stage": "gather", "message": "Lectura", "iteration": 1, "at": 200}],
                            "tools": [
                                {
                                    "name": "read_file",
                                    "status": "ok",
                                    "target": "app.py",
                                    "output": "evidencia",
                                    "duration_ms": 20,
                                    "at": 300,
                                }
                            ],
                        },
                    }
                ],
                reset=True,
            )
            await _wait_until(pilot, lambda: bool(chat.query(ToolRow)))
            step = chat.query_one(TurnSteps).steps[0]
            assert step.verb == "gather" and step.status == "bad"
            assert chat.query_one(ToolRow).has_detail
            engine.process.assert_not_called()

    asyncio.run(pilot_history())
