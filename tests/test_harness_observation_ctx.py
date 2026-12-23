from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nexo.llm_providers.base import ToolCall
from nexo.tool_schemas import registry_tool_definitions
from nexo.turn_observations import TurnObservationStore, grep_tool_output, observation_scope, read_tool_output
from nexo.turn_tool_loop import ToolLoopStepResult, TurnToolLoop
from tests.test_turn_tool_loop import _registry_with_echo


def test_retention_is_scoped_and_cleared_on_failure() -> None:
    with pytest.raises(RuntimeError, match="failed turn"):
        with observation_scope() as first:
            ref = first.retain("password=not-visible-at-all")
            assert read_tool_output(ref.obs_id).output == "password=[REDACTED]"
            with observation_scope():
                assert read_tool_output(ref.obs_id).blocked_reason == "observation_unavailable"
            assert read_tool_output(ref.obs_id).ok
            raise RuntimeError("failed turn")
    assert first.get(ref.obs_id) is None
    assert read_tool_output(ref.obs_id).blocked_reason == "observation_unavailable"


def test_observation_store_eviction_expiry_deduplication_and_utf8_limit() -> None:
    now = 0.0
    store = TurnObservationStore(max_bytes=12, ttl_seconds=5, clock=lambda: now)
    old = store.retain("hello world")
    assert store.retain("hello world") == old
    fresh = store.retain("ñ" * 8)
    assert (fresh.chars, fresh.bytes, fresh.retained_bytes) == (8, 16, 12)
    assert store.get(old.obs_id) is None
    assert store.get(fresh.obs_id) == "ñ" * 6
    now = 5.0
    assert store.get(fresh.obs_id) is None


def test_bounded_read_and_literal_grep_page_across_boundaries() -> None:
    with observation_scope() as store:
        text = "start\n" + " " * (256 * 1024 - 8) + "literal .* mark"
        ref = store.retain(text)
        page = read_tool_output(ref.obs_id, 0, 5)
        assert page.ok and page.output.startswith("start\n")
        assert page.artifacts["next_offset"] == 5
        assert grep_tool_output(ref.obs_id, "literal .*").artifacts["matches"][0]["offset"] == len(text) - 15
        assert grep_tool_output(ref.obs_id, ".*").artifacts["matches"] == []
        resumed = grep_tool_output(ref.obs_id, ".*", offset=256 * 1024)
        assert resumed.artifacts["matches"][0]["offset"] == text.index(".*")
        with pytest.raises(ValueError, match="pattern"):
            grep_tool_output(ref.obs_id, "x" * 129)
        with pytest.raises(ValueError, match="offset"):
            read_tool_output(ref.obs_id, -1)


def test_real_registry_recovers_twelve_identical_observations_without_repeating_full_output(tmp_path: Path) -> None:
    large = ("info test line\n" * 680) + "marker attested by verifier"
    registry = _registry_with_echo(tmp_path, echo_output=large)
    selected = {"echo_tool", "grep_tool_output", "read_tool_output"}
    definitions = tuple(item for item in registry_tool_definitions(registry) if item.name in selected)
    assert {item.name for item in definitions} == selected
    assert not selected.intersection({item.name for item in registry.public_specs()} - {"echo_tool"})

    invocations = 0
    obs_id = ""

    def step(messages, tools, *, streaming: bool = False) -> ToolLoopStepResult:
        nonlocal invocations, obs_id
        invocations += 1
        if invocations == 1:
            calls = tuple(
                ToolCall(id=f"emit-{idx}", name="echo_tool", arguments=json.dumps({"counter": idx}))
                for idx in range(12)
            )
            return ToolLoopStepResult(content="", tool_calls=calls)
        if invocations == 2:
            observations = [
                part.content for item in messages if getattr(item, "role", "") == "tool" for part in item.content
            ]
            assert len(observations) == 12
            refs = [re.search(r"obs_[a-f0-9]{24}", output) for output in observations]
            assert all(match is not None for match in refs)
            [obs_id] = {match[0] for match in refs if match is not None}
            assert sum(map(len, observations)) < len(large)
            return ToolLoopStepResult(
                content="",
                tool_calls=(
                    ToolCall(
                        id="recover",
                        name="grep_tool_output",
                        arguments=json.dumps({"obs_id": obs_id, "pattern": "attested"}),
                    ),
                ),
            )
        if invocations == 3:
            assert "marker attested by verifier" in messages[-1].content[0].content
            return ToolLoopStepResult(content="Verificado")
        return ToolLoopStepResult(content="Verificado")

    result = TurnToolLoop(step_caller=step, registry=registry).run(
        [{"role": "user", "content": "Recupera el marcador de la observacion."}],
        definitions,
    )
    assert result.stopped_reason == "completed"
    assert result.steps[-1].tool_name == "grep_tool_output" and result.steps[-1].status == "ok"
    assert read_tool_output(obs_id).blocked_reason == "observation_unavailable"
