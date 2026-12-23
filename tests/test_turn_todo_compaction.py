from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.config import Settings
from nexo.core import ChatbotEngine
from nexo.session import SessionManager
from nexo.tool_schemas import registry_tool_definitions
from nexo.turn_todos import TurnTodoCheckpoint
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop
from tests.test_compact_command import GOOD_MODEL_OUTPUT


def test_todo_checkpoint_reaches_the_native_prompt_after_compaction_and_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("EMBEDDINGS_ENABLED", "0")
    (tmp_path / ".git").mkdir()
    settings = Settings(workspace_path=tmp_path, max_history_messages=4)
    engine = ChatbotEngine._create_for_project(settings, tmp_path)
    created = engine.tool_registry.execute(
        "turn_todo",
        _source="turn_tool_loop",
        task_id="task-1",
        objective="Confirmar la salida del parser con token=test-not-for-logs",
        status="in_progress",
        acceptance="Los errores tienen posicion.",
    )
    assert created.ok
    for n in range(8):
        engine.session.memory.add("user" if n % 2 == 0 else "assistant", f"Turno anterior {n}")
    assert engine.session.memory.snapshot()[1]
    monkeypatch.setattr(
        engine.model_caller, "call_model", lambda *args, **kwargs: SimpleNamespace(response=GOOD_MODEL_OUTPUT)
    )
    assert "Conversacion compactada" in engine.process("/compact")
    assert "test-not-for-logs" not in engine.session.state_store.state_file.with_name("turn-todos.json").read_text(
        encoding="utf-8"
    )

    reopened = ChatbotEngine._create_for_project(settings, tmp_path)
    observed: list[str] = []

    def provider(messages, tools, *, streaming=False):
        observed.append(messages[-1]["content"])
        return ToolLoopStepResult(content="Continua")

    definitions = registry_tool_definitions(reopened.tool_registry, mode="BUILD")
    assert any(item.name == "turn_todo" for item in definitions)
    result = TurnToolLoop(step_caller=provider, registry=reopened.tool_registry).run(
        [{"role": "user", "content": "Sigue"}], definitions
    )
    assert result.stopped_reason == "completed"
    assert all("task-1 [in_progress]" in message and "Los errores tienen posicion." in message for message in observed)
    assert all("test-not-for-logs" not in message for message in observed)
    reopened.session.clear()
    assert TurnTodoCheckpoint(reopened.session.state_store.state_file).load() == ()


def test_checkpoint_stays_with_its_conversation_and_old_state_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nexo.conversation_scope import PermissionMode
    from tests.test_file_mutation_workspace_fences import Env

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = Env(tmp_path / "a", PermissionMode.ACCEPT_EDITS)
    b = Env(tmp_path / "b", PermissionMode.ACCEPT_EDITS)
    assert a.registry.execute(
        "turn_todo",
        _source="turn_tool_loop",
        task_id="one",
        objective="Guardar",
        status="pending",
        acceptance="Restaurar",
    ).ok
    historical = SessionManager.create_for_project(
        b.context, default_mode="programacion", max_messages=4, summary_max_chars=500
    )
    assert TurnTodoCheckpoint(historical.session.state_store.state_file).load() == ()
    assert [item.task_id for item in TurnTodoCheckpoint(a.context.profile.state_file).load()] == ["one"]
