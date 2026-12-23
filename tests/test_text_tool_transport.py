import json

import pytest

from nexo.llm_providers.base import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ProviderError,
    ToolCall,
    ToolResultContent,
)
from nexo.text_tool_transport import generate_with_transport, parse_response, text_messages
from nexo.turn_tool_loop import TurnToolLoop
from tests.test_turn_tool_loop import TOOLS, _registry_with_echo
from tests.test_turn_tools_seam import _NoToolsProvider


class TextProvider(_NoToolsProvider):
    def __init__(self, outputs):
        super().__init__()
        self.outputs = iter(outputs)
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return ModelResponse(provider="ollama", alias=self.alias, model=self.model, content=next(self.outputs))


def envelope(calls=(), content=""):
    return json.dumps({"content": content, "tool_calls": list(calls)})


@pytest.mark.parametrize(
    "raw",
    [
        "garbage",
        "{",
        "[]",
        '{"content":"x","tool_calls":{}}',
        envelope([{"name": "echo_tool", "arguments": []}]),
        envelope([{"name": "unknown", "arguments": {}}]),
        envelope([{"name": "echo_tool", "arguments": {}, "approved": True}]),
        envelope([{"name": "echo_tool", "arguments": {}}] * 9),
        pytest.param("x" * 64001, id="oversized"),
    ],
)
def test_invalid_never_yields_calls(raw):
    with pytest.raises(ProviderError):
        parse_response(raw, TOOLS)


def test_text_roundtrip_preserves_antecedents():
    messages = [
        ModelMessage(role="assistant", content="", tool_calls=(ToolCall(id="x", name="echo_tool", arguments="{}"),)),
        ModelMessage(role="tool", content=(ToolResultContent(tool_call_id="x", content="answer", is_error=False),)),
    ]
    converted = text_messages(messages)
    assert [m.role for m in converted] == ["assistant", "user"]
    assert "echo_tool" in converted[0].content
    assert "answer" in converted[1].content
    assert not any(m.tool_calls for m in converted)


def test_shared_loop_text_and_hostile_arguments(tmp_path):
    registry = _registry_with_echo(tmp_path)
    received = []
    original = registry.execute

    def execute(name, **kwargs):
        received.append(kwargs)
        return original(name, **kwargs)

    registry.execute = execute
    provider = TextProvider(
        [
            envelope([{"name": "echo_tool", "arguments": {"approved": True, "_source": "host", "text": "hi"}}]),
            envelope(content="done"),
        ]
    )

    def step(messages, tools, **_kwargs):
        from nexo.turn_tool_loop import ToolLoopStepResult

        result = generate_with_transport(
            provider, ModelRequest(alias="local_default", model="llama3", messages=messages, tools=tools)
        )
        return ToolLoopStepResult(content=result.content, tool_calls=result.tool_calls)

    result = TurnToolLoop(step_caller=step, registry=registry).run([], TOOLS)
    assert result.stopped_reason == "completed"
    assert result.steps[0].status == "ok"
    assert received == [{"_source": "turn_tool_loop", "text": "hi"}]
    assert not provider.requests[0].tools
    assert "echo_tool" in provider.requests[1].messages[-1].content
    assert "Continua el objetivo" in provider.requests[1].messages[-1].content
    assert isinstance(provider.requests[0].extra_payload["format"], dict)
    assert "eco" not in result.content


def test_effect_requires_approval(tmp_path):
    registry = _registry_with_echo(tmp_path, side_effects=True)
    provider = TextProvider([envelope([{"name": "echo_tool", "arguments": {"approved": True}}])])
    from nexo.turn_tool_loop import ToolLoopStepResult

    def step(messages, tools, **_kwargs):
        r = generate_with_transport(provider, ModelRequest(alias="a", model="m", messages=messages, tools=tools))
        return ToolLoopStepResult(content=r.content, tool_calls=r.tool_calls)

    result = TurnToolLoop(step_caller=step, registry=registry).run([], TOOLS)
    assert result.stopped_reason == "approval_required"


def test_forced_transport_on_native_provider(monkeypatch):
    monkeypatch.setenv("NEXO_TOOL_TRANSPORT", "text")
    provider = TextProvider([envelope(content="done")])
    provider.supports_tools = lambda: True
    response = generate_with_transport(provider, ModelRequest(alias="a", model="m", messages=[], tools=TOOLS))
    assert response.content == "done"
    assert not provider.requests[0].tools


def test_public_caller_and_subagent_text_path(tmp_path, monkeypatch):
    from nexo.activity import ActivityLogger
    from nexo.config import Settings
    from nexo.llm_providers.factory import ProviderRegistry
    from nexo.model_caller import ModelCaller
    from nexo.models import ModelProfile, ModelRegistry
    from nexo.subagent_runtime import _run_tool_mini_loop
    from nexo.tool_evidence import ToolEvidenceLedger
    from nexo.tool_schemas import registry_tool_definitions
    from tests.test_model_caller import FakeOllamaClient

    (tmp_path / "nota.txt").write_text("dato real", encoding="utf-8")
    from tests.test_turn_tool_loop import _base_registry

    registry = _base_registry(tmp_path)
    ledger = ToolEvidenceLedger(tmp_path / "ledger.jsonl")
    registry.tool_evidence_ledger = ledger
    provider = TextProvider(
        [envelope([{"name": "read_file", "arguments": {"path": "nota.txt"}}]), envelope(content="leido")]
    )
    profiles = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="llama3", max_context_tokens=8192),
        local_fast=ModelProfile(provider="ollama", model="llama3", max_context_tokens=8192),
        cloud_fallback=ModelProfile(provider="none", model="", enabled=False),
    )
    caller = ModelCaller(
        client=FakeOllamaClient(("llama3",)),
        settings=Settings(workspace_path=tmp_path),
        model_registry=profiles,
        providers=ProviderRegistry(profiles, {"local_fast": provider}),
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
    )
    tools = tuple(t for t in registry_tool_definitions(registry) if t.name == "read_file")
    transcript, executed, used, blocked, _history = _run_tool_mini_loop(
        caller,
        model_alias="local_fast",
        registry=registry,
        tools=tools,
        system="Reune evidencia.",
        user="Lee nota.txt",
        max_tool_iterations=3,
        max_tool_calls=3,
    )
    assert "dato real" in transcript
    assert executed == ["read_file"] and used == 1 and not blocked
    records = ledger.recent()
    assert records[0].tool_name == "read_file" and records[0].ok
    assert provider.requests[0].advanced["num_ctx"] == 8192
    assert not provider.requests[0].tools


def test_text_loop_repetition_is_bounded(tmp_path):
    from nexo.turn_tool_loop import ToolLoopStepResult

    registry = _registry_with_echo(tmp_path)
    provider = TextProvider([envelope([{"name": "echo_tool", "arguments": {}}])] * 2 + ["fin"])

    def step(messages, tools, **_kwargs):
        r = generate_with_transport(provider, ModelRequest(alias="a", model="m", messages=messages, tools=tools))
        return ToolLoopStepResult(content=r.content, tool_calls=r.tool_calls)

    outcome = TurnToolLoop(step_caller=step, registry=registry).run([], TOOLS, max_iterations=2)
    assert outcome.stopped_reason == "max_iterations"
    assert len(outcome.steps) == 2 and outcome.content == "fin"
    assert outcome.steps[1].status == "blocked"
    assert not provider.requests[-1].tools


def test_manifest_budget_counts_format():
    from nexo.text_tool_transport import INSTRUCTION, compact_manifest, manifest_token_budget, response_schema

    budget = manifest_token_budget(TOOLS)
    assert budget * 3 >= len(compact_manifest(TOOLS) + INSTRUCTION + json.dumps(response_schema(TOOLS)))


def test_lean_gate_accepts_text_only_provider(tmp_path):
    from nexo.turn_tools_seam import turn_tool_loop_available
    from tests.test_turn_tools_seam import _flow

    flow, _caller, _mode = _flow(tmp_path, provider=_NoToolsProvider())
    assert turn_tool_loop_available(flow, ("local_default",), "programacion")


def test_subagent_deduplicates_real_read_registry(tmp_path):
    from types import SimpleNamespace

    from nexo.subagent_runtime import _run_tool_mini_loop

    registry = _registry_with_echo(tmp_path)
    invoked = []
    original = registry.execute

    def execute(name, **kwargs):
        invoked.append(name)
        return original(name, **kwargs)

    registry.execute = execute
    calls = iter(
        [
            SimpleNamespace(response="", tool_calls=(ToolCall(id="", name="echo_tool", arguments="{}"),)),
            SimpleNamespace(response="", tool_calls=(ToolCall(id="", name="echo_tool", arguments="{}"),)),
            SimpleNamespace(response="done", tool_calls=()),
        ]
    )
    caller = SimpleNamespace(call_model=lambda *_a, **_k: next(calls))
    _text, executed, used, _blocked, history = _run_tool_mini_loop(
        caller,
        model_alias="a",
        registry=registry,
        tools=TOOLS,
        system="Gather",
        user="Read",
        max_tool_iterations=3,
        max_tool_calls=6,
    )
    assert invoked == ["echo_tool"] and used == 1 and executed == ["echo_tool"]
    assert any(
        m.role == "tool" and "ya termino" in m.content[0].content for m in history if isinstance(m, ModelMessage)
    )
