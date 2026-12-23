from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers import memory_actions as actions
from nexo.conversation_scope import ConversationScope
from nexo.http_handlers.http_action_grants import HttpActionGrantStore
from nexo.operational_memory import OperationalMemory


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "_GRANTS", HttpActionGrantStore())
    memory = OperationalMemory.for_data_dir(tmp_path)
    memory.record_failure(module_path="app.py", error_signature="TypeError")
    learning = Mock()
    learning.maybe_run_dream_cycle.return_value = SimpleNamespace(
        ran=True, last_dream_turn=5, last_dream_at="now", snapshot=SimpleNamespace(profile="profile", context="context")
    )
    engine = SimpleNamespace(
        agent_runtime=SimpleNamespace(operational_memory=memory),
        learning_runtime=learning,
        turn_count=5,
        last_dream_turn=0,
        last_dream_at="",
        settings=SimpleNamespace(dream_interval_turns=10, dream_interval_seconds=300),
    )
    session = SimpleNamespace(engine=engine, sync_bindings_if_idle=lambda callback: callback(engine) or True)
    scope = ConversationScope("a", tmp_path / "scratch", primary_working_directory=tmp_path)
    emitted = []
    context = RequestContext("memory.action", "a", "r", emitted.append, lambda: scope, lambda: session)

    def call(operation, **args):
        emitted.clear()
        actions.handle(context, {"operation": operation, **args})
        return emitted[-1]

    return SimpleNamespace(call=call, memory=memory, engine=engine, session=session)


def test_forget_requires_grant_then_persists_exact_removal(env, tmp_path):
    [pattern] = env.call("status")["result"]["patterns"]
    plan = env.call("forget", pattern_id=pattern["id"])["result"]
    assert plan["status"] == "approval_required" and env.memory.snapshot().failure_patterns
    result = env.call("forget", pattern_id=pattern["id"], approval_id=plan["approval_id"], confirmation_token="forget")
    assert result["result"]["status"] == "ok" and result["result"]["patterns"] == []
    assert not OperationalMemory.for_data_dir(tmp_path).snapshot().failure_patterns
    assert (
        env.call("forget", pattern_id=pattern["id"], approval_id=plan["approval_id"], confirmation_token="forget")[
            "type"
        ]
        == "error"
    )


def test_changed_pattern_and_wrong_confirmation_never_erase(env):
    pattern = env.call("status")["result"]["patterns"][0]
    plan = env.call("forget", pattern_id=pattern["id"])["result"]
    assert (
        env.call("forget", pattern_id=pattern["id"], approval_id=plan["approval_id"], confirmation_token="dream")[
            "type"
        ]
        == "error"
    )
    env.memory.record_failure(module_path="app.py", error_signature="TypeError")
    assert (
        env.call("forget", pattern_id=pattern["id"], approval_id=plan["approval_id"], confirmation_token="forget")[
            "type"
        ]
        == "error"
    )
    assert env.memory.snapshot().failure_patterns[0].frequency == 2


def test_dream_uses_existing_cycle_once_after_confirmation(env):
    plan = env.call("dream")["result"]
    env.engine.learning_runtime.maybe_run_dream_cycle.assert_not_called()
    assert env.call("dream", approval_id=plan["approval_id"], confirmation_token="dream")["result"]["status"] == "ok"
    assert env.engine.learning_runtime.maybe_run_dream_cycle.call_args.kwargs["force"] is True
    assert env.engine.last_dream_turn == 5 and env.engine.learning_context == "context"
    assert env.call("dream", approval_id=plan["approval_id"], confirmation_token="dream")["type"] == "error"
    env.engine.learning_runtime.maybe_run_dream_cycle.assert_called_once()


def test_other_live_memory_instance_cannot_resurrect_forgotten_pattern(env, tmp_path):
    other = OperationalMemory.for_data_dir(tmp_path)
    pattern = env.memory.pattern_catalog()[0]
    assert env.memory.forget_pattern(pattern["id"])
    other.record_repair(module_path="other.py", change_type="fix", tests_passed=True, attempts=1)
    assert not env.memory.snapshot().failure_patterns
    assert len(env.memory.snapshot().repair_patterns) == 1


def test_busy_unknown_fields_and_restarted_grants_fail_closed(env, monkeypatch):
    assert env.call("status", path="elsewhere")["type"] == "error"
    plan = env.call("dream")["result"]
    monkeypatch.setattr(actions, "_GRANTS", HttpActionGrantStore())
    assert env.call("dream", approval_id=plan["approval_id"], confirmation_token="dream")["type"] == "error"
    env.session.sync_bindings_if_idle = lambda callback: False
    assert env.call("dream")["type"] == "error"
    env.engine.learning_runtime.maybe_run_dream_cycle.assert_not_called()


def test_memory_actions_reach_real_engine_and_force_local_dream(tmp_path, monkeypatch):
    from nexo.core import ChatbotEngine
    from tests.test_bridge_graph import _Client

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

    client = _Client(tmp_path / "real", engine_factory=factory)
    try:
        assert client.call("memory.action", operation="status")[-1]["result"]["status"] == "ok"
        plan = client.call("memory.action", operation="dream")[-1]["result"]
        result = client.call(
            "memory.action", operation="dream", approval_id=plan["approval_id"], confirmation_token="dream"
        )[-1]
        assert result["result"]["status"] == "ok", result
        engine = client.engines["a"]
        assert engine.last_dream_at and engine.project_context.profile.dream_file.is_file()
    finally:
        client.mux.close()
