"""Una aprobacion cloud pausa, conserva presupuesto y nunca repite efectos previos."""

from types import SimpleNamespace

import pytest

from nexo.cloud_retry_store import CloudRetrySnapshot, CloudRetryStore
from nexo.llm_providers.base import ToolCall, ToolDefinition, normalize_model_messages
from nexo.model_caller import CloudFallbackApprovalRequired
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop

TOOLS = (ToolDefinition("read_file", "Read", {"type": "object"}),)
MESSAGES = [{"role": "user", "content": "Inspect"}]


def required(messages, tools):
    snapshot = CloudRetrySnapshot(
        attempt_id="native-attempt",
        conversation_id="native-conversation",
        selected_cloud_profile="cloud_fallback",
        profile_fingerprint="0" * 64,
        reason="native step",
        reasoning_effort="low",
        messages=normalize_model_messages(messages),
        tools=tools,
    )
    return CloudFallbackApprovalRequired(
        SimpleNamespace(attempt_id=snapshot.attempt_id, provider="qa", model="qa"), snapshot
    )


def registry(executed):
    def execute(name, **kwargs):
        executed.append((name, kwargs))
        return SimpleNamespace(status="ok", output="42", blocked_reason="", requires_approval=False)

    return SimpleNamespace(execute=execute)


def test_approval_is_not_retried_and_restart_does_not_reexecute_or_replenish(tmp_path):
    executed, calls = [], []

    def first(messages, tools, *, streaming=False):
        calls.append(tools)
        if len(calls) == 1:
            return ToolLoopStepResult("", (ToolCall("read-1", "read_file", "{}"),), prompt_tokens=11)
        raise required(messages, tools)

    with pytest.raises(CloudFallbackApprovalRequired) as paused:
        TurnToolLoop(step_caller=first, registry=registry(executed)).run(MESSAGES, TOOLS, max_iterations=2)
    assert len(calls) == 2
    assert len(executed) == 1
    store = CloudRetryStore(tmp_path / "private")
    digest = store.save("job-native", paused.value.retry_snapshot)
    snapshot = CloudRetryStore(tmp_path / "private").load("job-native", expected_fingerprint=digest)
    checkpoint = snapshot.native_loop
    assert checkpoint.iteration == 2 and checkpoint.max_iterations == 2
    assert checkpoint.observation_budget == 24_000 - 2

    def final(messages, tools, *, streaming=False):
        assert tools == ()  # original limit exhausted: only final text remains
        return ToolLoopStepResult("done", prompt_tokens=7)

    outcome = TurnToolLoop(step_caller=final, registry=registry(executed)).run(
        list(snapshot.messages),
        checkpoint.tools,
        max_iterations=100,
        checkpoint=checkpoint,
        initial_step=ToolLoopStepResult("", (ToolCall("read-2", "read_file", "{}"),), prompt_tokens=13),
    )
    assert outcome.content == "done" and outcome.iterations == 2
    assert outcome.stopped_reason == "max_iterations"
    assert outcome.prompt_tokens == 31
    assert len(executed) == 2  # one before pause, one after; original read not repeated


def test_final_text_phase_survives_restart_without_another_tool(tmp_path):
    executed = []

    def first(messages, tools, *, streaming=False):
        if tools:
            return ToolLoopStepResult("", (ToolCall("read-1", "read_file", "{}"),))
        raise required(messages, tools)

    with pytest.raises(CloudFallbackApprovalRequired) as paused:
        TurnToolLoop(step_caller=first, registry=registry(executed)).run(MESSAGES, TOOLS, max_iterations=1)
    store = CloudRetryStore(tmp_path / "private")
    digest = store.save("job-native", paused.value.retry_snapshot)
    snapshot = store.load("job-native", expected_fingerprint=digest)
    assert snapshot.tools == ()
    assert snapshot.native_loop.phase == "final"

    def forbidden(*args, **kwargs):
        pytest.fail("The already approved final model response must be consumed once")

    outcome = TurnToolLoop(step_caller=forbidden, registry=registry(executed)).run(
        list(snapshot.messages),
        snapshot.native_loop.tools,
        checkpoint=snapshot.native_loop,
        initial_step=ToolLoopStepResult("final answer"),
    )
    assert outcome.content == "final answer" and len(executed) == 1


def test_duplicate_ids_block_before_any_tool_executes():
    executed = []
    outcome = TurnToolLoop(
        step_caller=lambda *args, **kwargs: ToolLoopStepResult(
            "", (ToolCall("same", "read_file", "{}"), ToolCall("same", "read_file", "{}"))
        ),
        registry=registry(executed),
    ).run(MESSAGES, TOOLS)
    assert outcome.stopped_reason == "error" and executed == []
