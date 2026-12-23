"""Un resultado nativo conserva su llamada assistant y su identidad en el wire."""

from types import SimpleNamespace

from nexo.llm_providers.base import ModelMessage, ToolCall, ToolDefinition, ToolResultContent, normalize_model_messages
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop


def test_loop_records_assistant_call_before_observation():
    seen = []
    call = ToolCall(id="call-read", name="read_file", arguments='{"path":"a.py"}')

    def step(messages, tools):
        seen.append(normalize_model_messages(messages))
        return (
            ToolLoopStepResult(content="", tool_calls=(call,)) if len(seen) == 1 else ToolLoopStepResult(content="42")
        )

    registry = SimpleNamespace(
        execute=lambda *a, **kw: SimpleNamespace(status="ok", output="42", blocked_reason="", requires_approval=False)
    )
    result = TurnToolLoop(step_caller=step, registry=registry).run(
        [{"role": "user", "content": "Inspect"}], (ToolDefinition("read_file", "Read", {}),)
    )
    assert result.content == "42"
    assert seen[1][-2].role == "assistant"
    assert seen[1][-2].tool_calls == (call,)
    assert seen[1][-1].role == "tool"
    assert isinstance(seen[1][-1].content[0], ToolResultContent)
    assert seen[1][-1].content[0].tool_call_id == call.id


def test_normalization_retains_typed_native_calls():
    call = ToolCall(id="call-read", name="read_file", arguments='{"path":"a.py"}')
    message = ModelMessage(role="assistant", content="", tool_calls=(call,))
    assert normalize_model_messages((message,))[0].tool_calls == (call,)
