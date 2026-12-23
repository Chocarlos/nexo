"""Sondas de arranque con el cliente de la TUI, bridge y engine reales."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from nexo.agent_actions import AgentAction
from nexo.bridge import build_production_bridge, protocol
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.recovery import _scope_digest, bind_checkpoint
from nexo.conversation_scope import ConversationScopeStore, PermissionMode
from nexo.terminal.app import TerminalFaceApp
from nexo.terminal.recovery import RecoveryPrompt
from tests.terminal_bridge_harness import EngineProbe
from tests.test_terminal_face_app import _wait_until
from tests.test_terminal_mission_conductor import APPROVAL, CLOSE, _wait


@pytest.fixture
def interrupted_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> tuple[EngineProbe, str, str]:
    monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR", raising=False)
    with EngineProbe(tmp_path / "first", gate_first=True) as first:
        client = first.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        conversation_id = client.active_conversation_id
        if getattr(request, "param", False):
            store = ConversationScopeStore(first.data_root)
            store.update(
                conversation_id,
                lambda scope: scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True),
            )
        client.chat("trabaja")
        assert first.entered.wait(10)
        job_id = first.engine.response_cycle.current_job_id
        assert job_id
        runtime = first.engine.agent_runtime
        runtime.job_store.save(replace(runtime.get_job(job_id), affected_paths=("calc.py",)))
        client.close(timeout=15)
        original_job = first.engine.agent_runtime.get_job(job_id)
        assert original_job.status == "planning"
        assert original_job.artifacts["interrupted_checkpoint"]["job_id"] == job_id

    return first, conversation_id, job_id


def _reopen(tmp_path: Path, first: EngineProbe, *, gate_first: bool = False) -> EngineProbe:
    probe = EngineProbe(tmp_path, actions=[CLOSE], gate_first=gate_first)
    probe.project, probe.data_root = first.project, first.data_root
    return probe


def _offered(probe: EngineProbe) -> str:
    def offers() -> list[str]:
        return [
            event["operation_id"]
            for event in probe.events.of(protocol.EVT_RUNTIME_STATUS)
            if event.get("recovery") is True and event.get("operation_id", "").startswith("recovery:checkpoint:")
        ]

    _wait(offers)
    return offers()[-1]


def test_restart_offers_same_checkpoint_twice_then_resumes(
    tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str]
) -> None:
    first, conversation_id, job_id = interrupted_turn
    store = ConversationScopeStore(first.data_root)
    original_scope = store.load(conversation_id)
    original_job = first.engine.agent_runtime.get_job(job_id)
    assert original_scope.interrupted_job_id == job_id
    assert "interrupted_recovery_binding" in original_job.artifacts, tuple(original_job.artifacts)
    assert original_job.artifacts["interrupted_recovery_binding"]["scope_digest"] == _scope_digest(original_scope)
    offer_ids = []
    for restart in ("second", "third"):
        with _reopen(tmp_path / restart, first) as probe:
            client = probe.client
            assert client is not None
            client.start()
            client.wait_ready(15)
            assert client.active_conversation_id == conversation_id
            offer_id = _offered(probe)
            assert offer_id.startswith("recovery:checkpoint:choose:")
            offer_ids.append(offer_id)
            scope = store.load(conversation_id)
            assert scope.interrupted_job_id == job_id
            assert scope.permission_mode == original_scope.permission_mode
            assert probe.engine.agent_runtime.get_job(job_id) == original_job
            assert not probe.calls
            if restart == "third":
                request_id = client.send(
                    protocol.REQ_RECOVERY_DECIDE,
                    conversation_id=conversation_id,
                    operation_id=offer_id,
                    decision="resume",
                )
                _wait(
                    lambda: (
                        store.load(conversation_id).interrupted_job_id is None
                        or probe.events.of(protocol.EVT_ERROR)
                        or any(
                            event.get("status") == "interrupted" and not event.get("recovery")
                            for event in probe.events.of(protocol.EVT_RUNTIME_STATUS)
                        )
                    )
                )
                assert not probe.events.of(protocol.EVT_ERROR), probe.events.items
                final = probe.engine.agent_runtime.get_job(job_id)
                assert final.status == "completed", (
                    final.status,
                    final.artifacts.get("workspace_lock_result"),
                    final.artifacts.get("actions"),
                    len(probe.calls),
                    probe.events.of(protocol.EVT_RUNTIME_STATUS),
                )
                assert store.load(conversation_id).interrupted_job_id is None
                assert probe.engine.conversation_scope.interrupted_job_id is None
                assert (
                    probe.engine.tool_registry.filesystem_scope_resolver.conversation_scope.interrupted_job_id is None
                )
                assert any(event.get("id") == request_id for event in probe.events.of(protocol.EVT_ACK))
    assert offer_ids[0] == offer_ids[1]


def test_cancel_recovery_keeps_checkpoint(tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str]) -> None:
    first, conversation_id, job_id = interrupted_turn
    with _reopen(tmp_path / "cancel", first, gate_first=True) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        offer_id = _offered(probe)
        client.send(
            protocol.REQ_RECOVERY_DECIDE, conversation_id=conversation_id, operation_id=offer_id, decision="resume"
        )
        _wait(lambda: probe.entered.is_set() or probe.events.of(protocol.EVT_ERROR))
        assert not probe.events.of(protocol.EVT_ERROR), probe.events.items
        client.cancel(offer_id)
        _wait(
            lambda: any(
                event.get("operation_id") == offer_id
                and event.get("status") == "interrupted"
                and event.get("recovery") is not True
                for event in probe.events.of(protocol.EVT_RUNTIME_STATUS)
            )
        )
        assert ConversationScopeStore(first.data_root).load(conversation_id).interrupted_job_id == job_id
        job = probe.engine.agent_runtime.get_job(job_id)
        assert job.artifacts["interrupted_checkpoint"]["job_id"] == job_id
        assert "runtime_lock" not in job.artifacts


@pytest.mark.parametrize("decision", ["resume", "discard"])
def test_terminal_startup_asks_before_deciding(
    tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str], decision: str
) -> None:
    first, conversation_id, job_id = interrupted_turn
    store = ConversationScopeStore(first.data_root)

    async def drive(probe: EngineProbe) -> None:
        async with probe.app.run_test(size=(60, 20)) as pilot:
            await _wait_until(
                pilot,
                lambda: (
                    isinstance(probe.app.screen, RecoveryPrompt)
                    and getattr(probe.app.focused, "id", None) == "recovery-later"
                ),
            )
            assert not probe.calls
            assert store.load(conversation_id).interrupted_job_id == job_id
            await pilot.click(f"#recovery-{decision}")
            await _wait_until(
                pilot,
                lambda: (
                    store.load(conversation_id).interrupted_job_id is None
                    and not isinstance(probe.app.screen, RecoveryPrompt)
                ),
            )
            expected = "completed" if decision == "resume" else "cancelled"
            assert probe.engine.agent_runtime.get_job(job_id).status == expected

    with _reopen(tmp_path / "pilot", first) as probe:
        assert probe.client is not None
        probe.app = TerminalFaceApp(bridge=probe.client, conversation_startup=True)
        asyncio.run(drive(probe))


@pytest.mark.parametrize("checkpoint", ["marker-only", "legacy", "bound"])
def test_pending_patch_requires_matching_human_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkpoint: str
) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "off")
    with EngineProbe(tmp_path / "seed") as first:
        client = first.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        conversation_id = client.active_conversation_id
        runtime = first.engine.agent_runtime
        action = AgentAction(
            action_type="apply_patch",
            risk_class="FILE_WRITE",
            args={"changes": [{"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"}]},
        )
        job = (
            runtime.create_job(
                kind="task",
                objective="Cambiar calc.py",
                input_query="Cambia calc.py",
                artifacts={"actions": [action.to_dict()], "mission_mode": "BUILD"},
            )
            .transition_to("planning")
            .transition_to("running")
        )
        runtime.job_store.save(job)
        runtime.active_job_id = job.job_id
        if checkpoint != "marker-only":
            assert runtime.checkpoint_interrupted_job() is not None
        store = ConversationScopeStore(first.data_root)
        store.update(
            conversation_id,
            lambda scope: replace(
                scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True),
                interrupted_job_id=job.job_id,
            ),
        )
        if checkpoint == "bound":
            bind_checkpoint(first.engine, runtime.get_job(job.job_id))
        target = first.project / "calc.py"
        assert "a - b" in target.read_text(encoding="utf-8")

    monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR")
    with _reopen(tmp_path / "restart", first) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        runtime = probe.engine.agent_runtime
        _wait(lambda: bool(runtime.last_tick_at))
        state = runtime.get_job(job.job_id)
        assert state.artifacts["actions"][0]["status"] == "pending"
        assert ("interrupted_checkpoint" in state.artifacts) is (checkpoint != "marker-only")
        assert "a - b" in target.read_text(encoding="utf-8")
        assert store.load(conversation_id).interrupted_job_id == job.job_id
        offer_id = _offered(probe)
        if checkpoint == "bound":
            assert ":choose:" in offer_id
            _decide(probe, conversation_id, offer_id)
            _wait(lambda: store.load(conversation_id).interrupted_job_id is None or probe.events.of(protocol.EVT_ERROR))
            assert not probe.events.of(protocol.EVT_ERROR)
            assert "a + b" in target.read_text(encoding="utf-8")
            replay = _decide(probe, conversation_id, offer_id)
            _wait(lambda: any(event.get("id") == replay for event in probe.events.of(protocol.EVT_ERROR)))
            assert store.load(conversation_id).interrupted_job_id is None
        else:
            assert ":discard:" in offer_id


def _decide(probe: EngineProbe, conversation_id: str, operation_id: str, decision: str = "resume") -> str:
    client = probe.client
    assert client is not None
    return client.send(
        protocol.REQ_RECOVERY_DECIDE, conversation_id=conversation_id, operation_id=operation_id, decision=decision
    )


@pytest.mark.parametrize("interrupted_turn", [True], indirect=True)
@pytest.mark.parametrize("change", ["file", "permissions", "workspace"])
def test_changed_binding_rejects_old_offer(
    tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str], change: str
) -> None:
    first, conversation_id, job_id = interrupted_turn
    store = ConversationScopeStore(first.data_root)
    with _reopen(tmp_path / "changed", first) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        offer_id = _offered(probe)
        assert ":choose:" in offer_id
        if change == "file":
            (first.project / "calc.py").write_text("edited = True\n", encoding="utf-8")
        elif change == "permissions":
            assert store.load(conversation_id).permission_mode is PermissionMode.AUTOMATIC
            store.update(conversation_id, lambda scope: scope.with_permission_mode(PermissionMode.ASK))
        else:
            store.update(conversation_id, lambda scope: scope.with_primary_working_directory(tmp_path))
        request_id = _decide(probe, conversation_id, offer_id)
        _wait(lambda: any(event.get("id") == request_id for event in probe.events.of(protocol.EVT_ERROR)))
        scope = store.load(conversation_id)
        assert scope.interrupted_job_id == job_id
        if change == "permissions":
            assert scope.permission_mode is PermissionMode.ASK
        assert not probe.calls
        assert probe.engine.agent_runtime.get_job(job_id).status == "planning"


def test_discard_orphan_persists_receipt_before_clearing(
    tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str]
) -> None:
    first, conversation_id, original_job_id = interrupted_turn
    orphan = "job_000000000000"
    store = ConversationScopeStore(first.data_root)
    store.update(conversation_id, lambda scope: replace(scope, interrupted_job_id=orphan))
    with _reopen(tmp_path / "orphan", first) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        offer_id = _offered(probe)
        assert ":discard:" in offer_id
        denied = _decide(probe, conversation_id, offer_id)
        _wait(lambda: any(event.get("id") == denied for event in probe.events.of(protocol.EVT_ERROR)))
        assert store.load(conversation_id).interrupted_job_id == orphan
        request_id = _decide(probe, conversation_id, offer_id, "discard")

        def decision_errors() -> list[dict]:
            return [
                event
                for event in probe.events.items
                if event.get("id") == request_id
                and event["type"]
                in {
                    protocol.EVT_ERROR,
                    protocol.EVT_BUSY,
                }
            ]

        _wait(lambda: store.load(conversation_id).interrupted_job_id is None or decision_errors())
        assert not decision_errors(), decision_errors()
        receipts = list(store.conversation_dir(conversation_id).glob("interrupted-discard-*.json"))
        assert len(receipts) == 1
        assert json.loads(receipts[0].read_text(encoding="utf-8")) == {"job_id": orphan, "decision": "discard"}
        assert probe.engine.agent_runtime.get_job(original_job_id).status == "planning"
        assert not probe.calls


@pytest.mark.parametrize("status", ["completed", "failed", "blocked"])
def test_settled_checkpoint_clears_without_reentry(
    tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str], status: str
) -> None:
    first, conversation_id, job_id = interrupted_turn
    runtime = first.engine.agent_runtime
    job = runtime.get_job(job_id)
    runtime.job_store.save(replace(job, status=status))
    store = ConversationScopeStore(first.data_root)
    with _reopen(tmp_path / status, first) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        _decide(probe, conversation_id, _offered(probe))
        _wait(lambda: store.load(conversation_id).interrupted_job_id is None)
        assert probe.engine.agent_runtime.get_job(job_id).status == status
        assert not probe.calls


def test_recovery_of_ambiguous_effect_blocks_without_replay(
    tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str]
) -> None:
    first, conversation_id, job_id = interrupted_turn
    runtime = first.engine.agent_runtime
    job = runtime.get_job(job_id)
    action = AgentAction(
        action_type="apply_patch",
        risk_class="FILE_WRITE",
        status="running",
        args={"changes": [{"path": "calc.py", "content": "effect = True\n"}]},
    )
    runtime.job_store.save(replace(job, status="running", artifacts={**job.artifacts, "actions": [action.to_dict()]}))
    store = ConversationScopeStore(first.data_root)
    with _reopen(tmp_path / "ambiguous", first) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        offer_id = _offered(probe)
        assert ":choose:" in offer_id
        request_id = _decide(probe, conversation_id, offer_id)
        _wait(lambda: any(event.get("id") == request_id for event in probe.events.of(protocol.EVT_ERROR)))
        blocked = probe.engine.agent_runtime.get_job(job_id)
        assert blocked.status == "blocked", probe.events.of(protocol.EVT_ERROR)
        assert blocked.artifacts["actions"][0]["result"]["effect_ambiguous"] is True
        assert store.load(conversation_id).interrupted_job_id == job_id
        assert "a - b" in (first.project / "calc.py").read_text(encoding="utf-8")
        assert not probe.calls


def test_desktop_cannot_decide_on_tui_lease(tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str]) -> None:
    first, conversation_id, job_id = interrupted_turn
    with _reopen(tmp_path / "tui-owner", first) as probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        offer_id = _offered(probe)
        production = build_production_bridge(data_root=first.data_root, conversation_id=conversation_id)
        desktop_events: list[dict[str, object]] = []
        desktop = BridgeMultiplexer(
            production.engine_factory,
            desktop_events.append,
            initial_conversation_id=production.initial_conversation_id,
            **production.ports,
        )
        try:
            desktop.handle({"type": protocol.REQ_HELLO})
            assert production.initial_conversation_id != conversation_id
            assert any(event["type"] == protocol.EVT_READY for event in desktop_events)
            assert not any(
                str(event.get("operation_id", "")).startswith("recovery:checkpoint:") for event in desktop_events
            )
            desktop.handle(
                {
                    "type": protocol.REQ_RECOVERY_DECIDE,
                    "id": "desktop-decision",
                    "conversation_id": conversation_id,
                    "operation_id": offer_id,
                    "decision": "discard",
                }
            )
            desktop.wait(10)
            assert any(
                event["type"] == protocol.EVT_ERROR and event.get("id") == "desktop-decision"
                for event in desktop_events
            )
            assert ConversationScopeStore(first.data_root).load(conversation_id).interrupted_job_id == job_id
            assert not probe.calls
        finally:
            desktop.close()


def test_recovery_pauses_for_separate_approval(tmp_path: Path, interrupted_turn: tuple[EngineProbe, str, str]) -> None:
    first, conversation_id, job_id = interrupted_turn
    probe = EngineProbe(tmp_path / "approval", actions=[APPROVAL, CLOSE])
    probe.project, probe.data_root = first.project, first.data_root
    store = ConversationScopeStore(first.data_root)
    with probe:
        client = probe.client
        assert client is not None
        client.start()
        client.wait_ready(15)
        _decide(probe, conversation_id, _offered(probe))
        _wait(lambda: store.load(conversation_id).interrupted_job_id is None or probe.events.of(protocol.EVT_ERROR))
        assert not probe.events.of(protocol.EVT_ERROR)
        assert probe.engine.agent_runtime.get_job(job_id).status == "awaiting_approval"
        assert any(event.get("job_id") == job_id for event in probe.events.of(protocol.EVT_APPROVAL))
        assert store.load(conversation_id).interrupted_job_id is None
        assert "a - b" in (first.project / "calc.py").read_text(encoding="utf-8")
