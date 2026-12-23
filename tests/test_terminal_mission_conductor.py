"""Sonda A3: bridge y engine reales, proveedor guionizado y almacenamiento temporal."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.bridge.protocol import encode_event
from nexo.bridge.runtime_approvals import DurableRuntimeApprovalAdapter
from nexo.cancellation import raise_if_cancelled
from nexo.conversation_scope import ConversationScopeStore
from tests.fake_model_providers import FakeOllamaProvider
from tests.test_headless_turn import _Harness, _project

OBJECTIVE = "Explica la funcion add de calc.py"
READ = {"action_type": "read_file", "args": {"path": "calc.py"}}
CLOSE = {"action_type": "close_job", "args": {"final_result": "add devuelve a - b."}}
APPROVAL = {"action_type": "request_approval", "args": {"reason": "Decision de la sonda"}}


class _GatedProvider(FakeOllamaProvider):
    def __init__(self, *, entered: threading.Event, release: threading.Event, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.entered, self.release = entered, release

    def generate(self, request: Any) -> Any:
        self.entered.set()
        assert self.release.wait(10), "No se libero el proveedor guionizado"
        raise_if_cancelled()
        return super().generate(request)


def _wait(predicate: Any, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "La sonda no alcanzo el estado esperado"
        time.sleep(0.01)


class _Probe:
    def __init__(
        self,
        base: Path,
        *,
        actions: list[dict[str, Any]] | None = None,
        mux_options: dict[str, Any] | None = None,
        **provider_options: Any,
    ) -> None:
        self.store = ConversationScopeStore(base / "data")
        if (base / "proyecto").exists():
            self.scope = self.store.load("a")
        else:
            root = _project(base)
            self.scope = self.store.create("a").open_as_project(root, data_root=self.store.data_root)
            self.store.save(self.scope)
        payload = {
            "actions": actions if actions is not None else [READ, CLOSE],
            "status": "COMPLETE",
            "completion_summary": "add devuelve a - b.",
            "summary": "add devuelve a - b.",
            "confidence": 1.0,
        }
        self.engine = _Harness(text=json.dumps(payload), **provider_options)(self.scope, self.store)
        self._health_patch = patch.object(
            self.engine.client,
            "list_models",
            return_value=tuple(profile.model for profile in self.engine.model_registry.iter_profiles()),
        )
        self._health_patch.start()
        self.engine.mode = "depuracion"
        self.runtime = self.engine.agent_runtime
        self.internal: list[str] = []
        self.engine.event_bus.subscribe("*", lambda event: self.internal.append(event.event_type))
        self.events: list[dict[str, Any]] = []
        self._tick_patch = patch.object(self.runtime, "tick", wraps=self.runtime.tick)
        self.tick = self._tick_patch.start()
        self.mux = BridgeMultiplexer(
            lambda _: self.engine,
            self.events.append,
            initial_conversation_id="a",
            runtime_approvals=DurableRuntimeApprovalAdapter(),
            **(mux_options or {}),
        )
        self.mux.handle({"type": "hello"})

    def chat(self, text: str) -> None:
        count = len([event for event in self.events if event["type"] == "turn.end"])
        self.mux.handle({"type": "chat", "conversation_id": "a", "text": text})
        _wait(lambda: len([event for event in self.events if event["type"] == "turn.end"]) > count)
        self.mux.wait(10)

    def job(self) -> Any:
        jobs = self.runtime.list_jobs()
        assert len(jobs) == 1, self.events
        return jobs[0]

    def call(self, request_type: str) -> dict[str, Any]:
        request_id = f"probe-{len(self.events)}"
        self.mux.handle({"type": request_type, "conversation_id": "a", "id": request_id})
        _wait(lambda: any(event.get("id") == request_id for event in self.events))
        return next(event for event in reversed(self.events) if event.get("id") == request_id)

    def settled(self, status: str) -> None:
        _wait(lambda: self.job().status == status)
        conductor = self.mux._sessions["a"]._mission_conductor
        if conductor is not None:
            _wait(lambda: not conductor.runtime_busy(self.runtime))

    def report(self, label: str) -> dict[str, Any]:
        result = {
            "case": label,
            "status": self.job().status,
            "ticks": self.tick.call_count,
            "wire": dict(Counter(event["type"] for event in self.events)),
            "runtime_status": [event.get("status") for event in self.events if event["type"] == "runtime.status"],
            "internal": dict(Counter(self.internal)),
            "actions": [
                [action["action_type"], action["status"]] for action in self.job().artifacts.get("actions", [])
            ],
            "messages": [event["text"] for event in self.events if event["type"] == "message"],
        }
        print(json.dumps(result, ensure_ascii=True, default=str))
        return result

    def close(self) -> None:
        self.mux.close()
        self._tick_patch.stop()
        self._health_patch.stop()


@pytest.fixture(autouse=True)
def _offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "0")
    monkeypatch.setenv("EMBEDDINGS_ENABLED", "0")
    monkeypatch.setenv("NEXO_LICENSE_ENFORCEMENT", "0")
    monkeypatch.setenv("NEXO_LICENSE_FILE", str(tmp_path / "license.json"))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    connections: list[str] = []

    def no_network(*args: Any, **kwargs: Any) -> Any:
        connections.append("network")
        raise AssertionError("La sonda no permite red")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    yield
    assert connections == []


@pytest.mark.parametrize("enabled", [False, True])
def test_mission_new_real_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    if enabled:
        monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    else:
        monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR", raising=False)
    probe = _Probe(tmp_path)
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        if enabled:
            probe.settled("completed")
        else:
            time.sleep(0.6)
        result = probe.report("b-on" if enabled else "a-default-off")
        assert result["status"] == ("completed" if enabled else "queued")
        assert (result["ticks"] > 0) is enabled
        features = next(event for event in probe.events if event["type"] == "ready")["capabilities"]["features"]
        assert (features.get("missions") == 1) is enabled
    finally:
        probe.close()


def test_resume_blocked_mission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    missing = {"action_type": "read_file", "args": {"path": "missing.txt"}}
    probe = _Probe(tmp_path, actions=[missing, CLOSE])
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        probe.settled("blocked")
        probe.report("c-blocked-before-resume")
        root = probe.scope.primary_working_directory
        assert root is not None
        (root / "missing.txt").write_text("contenido", encoding="utf-8")
        probe.chat(f"/resume {probe.job().job_id}")
        probe.settled("completed")
        probe.report("c-resume-blocked")
        assert probe.tick.call_count == 4
        probe.chat(f"/resume {probe.job().job_id}")
        assert probe.job().status == "completed" and probe.tick.call_count == 4
        assert any("no es resumible" in event.get("text", "") for event in probe.events)
    finally:
        probe.close()


@pytest.mark.parametrize("command", ["cancel", "resume", "reject"])
def test_approval_pause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    probe = _Probe(tmp_path, actions=[APPROVAL, CLOSE])
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        probe.settled("awaiting_approval")
        _wait(lambda: any(event["type"] == "approval" for event in probe.events))
        [approval] = [event for event in probe.events if event["type"] == "approval"]
        assert json.loads(encode_event(approval)) == approval
        assert approval["conversation_id"] == "a"
        assert approval["job_id"] == probe.job().job_id
        assert not any(event.get("recovery") for event in probe.events if event["type"] == "runtime.status")
        before = probe.report("c-approval-pause")
        assert before["ticks"] == 2
        probe.mux.handle({"type": "chat", "id": "blocked", "conversation_id": "a", "text": "/cancel texto"})
        assert any(event["type"] == "busy" and event["id"] == "blocked" for event in probe.events)
        if command == "reject":
            request = {"type": "reject", "conversation_id": "a", "turn_id": approval["turn_id"]}
            probe.mux.handle({**request, "job_id": "job_forged"})
            assert probe.job().status == "awaiting_approval"
            assert any("job_id no coincide" in event.get("message", "") for event in probe.events)
            probe.mux.handle({**request, "job_id": approval["job_id"]})
            probe.mux.wait(10)
            assert probe.job().status != "awaiting_approval"
            assert probe.tick.call_count == 2
            return
        text = "/cancel" if command == "cancel" else f"/resume {probe.job().job_id}"
        probe.chat(text)
        probe.report(f"c-approval-{command}")
        assert probe.job().status == ("cancelled" if command == "cancel" else "awaiting_approval")
        assert probe.tick.call_count == 2
    finally:
        probe.close()


def test_restart_queued_and_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR", raising=False)
    first = _Probe(tmp_path)
    try:
        first.chat(f"/mission new {OBJECTIVE}")
        job_id = first.job().job_id
        first.report("c-restart-before-queued")
    finally:
        first.close()
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    second = _Probe(tmp_path)
    try:
        second.settled("completed")
        second.report("c-restart-recovered-queued")
        assert second.job().job_id == job_id
        assert second.tick.call_count == 2
        action_ids = [action["action_id"] for action in second.job().artifacts["actions"]]
    finally:
        second.close()
    third = _Probe(tmp_path)
    try:
        time.sleep(0.6)
        third.report("c-restart-completed")
        assert third.job().job_id == job_id and third.job().status == "completed"
        assert third.tick.call_count == 0
        assert action_ids == [action["action_id"] for action in third.job().artifacts["actions"]]
    finally:
        third.close()


def test_restart_preserves_pending_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    first = _Probe(tmp_path, actions=[APPROVAL, CLOSE])
    try:
        first.chat(f"/mission new {OBJECTIVE}")
        first.settled("awaiting_approval")
        job_id = first.job().job_id
        action_ids = [action["action_id"] for action in first.job().artifacts["actions"]]
    finally:
        first.close()
    second = _Probe(tmp_path)
    try:
        time.sleep(0.6)
        second.report("c-restart-awaiting-approval")
        assert second.job().status == "awaiting_approval" and second.job().job_id == job_id
        assert second.tick.call_count == 0
        assert action_ids == [action["action_id"] for action in second.job().artifacts["actions"]]
        assert len([event for event in second.events if event["type"] == "approval"]) == 1
        assert any(event.get("recovery") for event in second.events if event["type"] == "runtime.status")
    finally:
        second.close()


def test_cancel_request_does_not_stop_background_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """El STOP de transporte solo conoce la operacion del pool, ya terminada."""
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    entered, release = threading.Event(), threading.Event()
    probe = _Probe(tmp_path, provider=_GatedProvider, entered=entered, release=release)
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        assert entered.wait(5)
        probe.mux.handle({"type": "cancel", "conversation_id": "a", "id": "stop-background"})
        assert any(
            event["type"] == "activity" and event.get("payload", {}).get("status") == "idle" for event in probe.events
        ), probe.events
        release.set()
        probe.settled("completed")
        probe.report("c-protocol-cancel-background")
        assert probe.tick.call_count == 2 and "job_cancelled" not in probe.internal
    finally:
        release.set()
        probe.close()


def test_background_job_has_no_agent_mission_projection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    probe = _Probe(tmp_path)
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        probe.settled("completed")
        assert not any(event["type"].startswith("mission.") for event in probe.events)
        snapshot = probe.call("mission.get")
        catalog = probe.call("mission.list")
        print(json.dumps({"case": "b-mission-queries", "snapshot": snapshot, "catalog": catalog}))
        assert snapshot["type"] == "mission.snapshot" and snapshot["mission"] is None
        assert catalog["type"] == "mission.catalog" and catalog["catalog"]["missions"] == []
    finally:
        probe.close()


def test_two_multiplexers_share_project_conductor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "on")
    first = _Probe(tmp_path)
    second = _Probe(tmp_path)
    try:
        conductor = first.mux._sessions["a"]._mission_conductor
        assert conductor is not None and conductor is second.mux._sessions["a"]._mission_conductor
        assert len(conductor._runtimes) == 2
        first.chat(f"/mission new {OBJECTIVE}")
        first.settled("completed")
        second.settled("completed")
        first.report("d-first-mux")
        second.report("d-second-mux")
        assert first.tick.call_count + second.tick.call_count == 2
        assert Counter(first.internal + second.internal)["mission_completed"] == 1
        assert all(action["status"] == "completed" for action in first.job().artifacts["actions"])
        first.close()
        assert conductor.active
    finally:
        first.close()
        second.close()


def test_default_del_host_enciende_el_conductor_sin_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """La terminal construye su bridge con mission_conductor_default=True (NEXO-sv7.3)."""
    monkeypatch.delenv("NEXO_BRIDGE_MISSION_CONDUCTOR", raising=False)
    probe = _Probe(tmp_path, mux_options={"mission_conductor_default": True})
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        probe.settled("completed")
        result = probe.report("tui-default-on")
        assert result["ticks"] == 2
    finally:
        probe.close()


def test_variable_off_gana_al_default_del_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXO_BRIDGE_MISSION_CONDUCTOR", "off")
    probe = _Probe(tmp_path, mux_options={"mission_conductor_default": True})
    try:
        probe.chat(f"/mission new {OBJECTIVE}")
        time.sleep(0.6)
        result = probe.report("tui-env-off")
        assert result["status"] == "queued" and result["ticks"] == 0
    finally:
        probe.close()


def test_fabrica_de_produccion_de_la_terminal_declara_el_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import nexo.bridge as bridge
    from nexo.terminal.bridge_client import production_multiplexer_factory

    bootstrap = SimpleNamespace(
        provider_registry=object(), settings=SimpleNamespace(), model_registry=SimpleNamespace(), client=object()
    )
    monkeypatch.setattr(bridge, "_build_engine", lambda workspace, **kwargs: bootstrap)
    started = production_multiplexer_factory(data_root=tmp_path)(lambda _event: None)
    try:
        assert started.multiplexer._mission_conductor_default is True
    finally:
        started.multiplexer.close()
