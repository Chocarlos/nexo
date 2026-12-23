from __future__ import annotations

import threading
import time
from base64 import b64encode
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.bridge import events, protocol
from nexo.bridge import multiplexer as bridge_multiplexer
from nexo.bridge.multiplexer import BridgeMultiplexer, SharedWorkspaceLockAuthority
from nexo.bridge.runtime_pool import PoolSnapshot
from nexo.bridge.service_ports import FileBridgeStatePort, MemoryBridgeStatePort
from nexo.conversation_scope import ConversationScope


@dataclass(frozen=True)
class _Summary:
    conversation_id: str
    title: str
    archived: bool = False
    runtime_status: str = protocol.RUNTIME_IDLE
    queued_position: int | None = None
    updated_at: str = "u1"

    def to_dict(self):
        return {
            "conversation_id": self.conversation_id,
            "title": self.title,
            "archived": self.archived,
            "runtime_status": self.runtime_status,
            "queued_position": self.queued_position,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class _AttachmentRef:
    attachment_id: str
    conversation_id: str
    display_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    source: str
    extraction_status: str
    created_at: str

    def to_dict(self):
        return {
            "attachment_id": self.attachment_id,
            "conversation_id": self.conversation_id,
            "display_name": self.display_name,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "source": self.source,
            "extraction_status": self.extraction_status,
            "created_at": self.created_at,
        }


class _Catalog:
    def __init__(self, tmp_path: Path, ids=("a", "b", "c")) -> None:
        self.tmp_path = tmp_path
        self.scopes = {
            conversation_id: ConversationScope(conversation_id, tmp_path / conversation_id) for conversation_id in ids
        }
        self.deleted: list[str] = []
        self.delete_calls: list[tuple[str, bool, str]] = []
        self.active_id = ids[0] if ids else None
        self.titles = {conversation_id: conversation_id.upper() for conversation_id in ids}
        self.runtime = dict.fromkeys(ids, (protocol.RUNTIME_IDLE, None))
        self.archived: set[str] = set()
        self.versions = dict.fromkeys(ids, 1)
        self.title_calls: list[tuple[str, str]] = []
        self._titled: set[str] = set()

    def list_summaries(self, *, include_archived=True):
        return tuple(
            _Summary(
                conversation_id,
                self.titles[conversation_id],
                archived=conversation_id in self.archived,
                runtime_status=self.runtime[conversation_id][0],
                queued_position=self.runtime[conversation_id][1],
                updated_at=f"u{self.versions[conversation_id]}",
            )
            for conversation_id in self.scopes
            if include_archived or conversation_id not in self.archived
        )

    def get_active_conversation_id(self):
        return self.active_id

    def contains(self, conversation_id):
        return conversation_id in self.scopes

    def scope_for(self, conversation_id):
        return self.scopes[conversation_id]

    def create(self, *, title="", activate=True):
        conversation_id = f"new-{len(self.scopes)}"
        self.scopes[conversation_id] = ConversationScope(conversation_id, self.tmp_path / conversation_id)
        self.titles[conversation_id] = title or "Nueva conversacion"
        self.runtime[conversation_id] = (protocol.RUNTIME_IDLE, None)
        self.versions[conversation_id] = 1
        if activate:
            self.active_id = conversation_id
        return _Summary(conversation_id, self.titles[conversation_id])

    def activate(self, conversation_id):
        self.active_id = conversation_id
        return _Summary(conversation_id, self.titles[conversation_id])

    def rename(self, conversation_id, title):
        self.titles[conversation_id] = title
        return _Summary(conversation_id, title)

    def archive(self, conversation_id):
        self.archived.add(conversation_id)
        self.versions[conversation_id] += 1
        if self.active_id == conversation_id:
            self.active_id = None
        return _Summary(
            conversation_id,
            self.titles[conversation_id],
            True,
            updated_at=f"u{self.versions[conversation_id]}",
        )

    def restore(self, conversation_id):
        self.archived.discard(conversation_id)
        self.versions[conversation_id] += 1
        return _Summary(
            conversation_id,
            self.titles[conversation_id],
            False,
            updated_at=f"u{self.versions[conversation_id]}",
        )

    def set_runtime_status(self, conversation_id, *, runtime_status, queued_position):
        self.runtime[conversation_id] = (runtime_status, queued_position)
        self.versions[conversation_id] += 1
        return _Summary(
            conversation_id,
            self.titles[conversation_id],
            runtime_status=runtime_status,
            queued_position=queued_position,
            updated_at=f"u{self.versions[conversation_id]}",
        )

    def ensure_title_from_first_message(self, conversation_id, text):
        if conversation_id not in self._titled:
            self._titled.add(conversation_id)
            self.title_calls.append((conversation_id, text))
            self.titles[conversation_id] = text[:30]
        return _Summary(conversation_id, self.titles[conversation_id])

    def delete(self, conversation_id, *, confirmed, expected_updated_at):
        self.delete_calls.append((conversation_id, confirmed, expected_updated_at))
        assert confirmed is True
        # Mismas salvaguardas que ConversationCatalog.delete: el multiplexer debe crear las condiciones.
        if conversation_id == self.active_id:
            raise RuntimeError("No se puede borrar la conversacion activa")
        if self.runtime[conversation_id][0] in {
            protocol.RUNTIME_RUNNING,
            protocol.RUNTIME_QUEUED,
            protocol.RUNTIME_AWAITING_APPROVAL,
        }:
            raise RuntimeError("No se puede borrar una conversacion con trabajo en curso")
        assert expected_updated_at == f"u{self.versions[conversation_id]}"
        self.deleted.append(conversation_id)
        self.scopes.pop(conversation_id)
        self.titles.pop(conversation_id)
        self.runtime.pop(conversation_id)
        self.versions.pop(conversation_id)
        self.archived.discard(conversation_id)


class _SessionState:
    def __init__(self) -> None:
        self.active_context = ""
        self.messages: list[dict] = []
        self.memory = SimpleNamespace(snapshot=lambda: (self.messages, ""))
        self.saved: list[str] = []

    def save(self) -> None:
        self.saved.append(self.active_context)


class _Engine:
    def __init__(self, scope: ConversationScope, gate: threading.Event | None = None) -> None:
        self.conversation_scope = scope
        self.session = _SessionState()
        self.pending_patch = None
        self.pending_action = None
        self.pending_plan = None
        self.agent_runtime = None
        self.event_bus = None
        self.gate = gate
        self.started = threading.Event()
        self.calls: list[str] = []
        self.attachment_calls: list[tuple[str, ...]] = []
        self.settings_seen: list[tuple[object, object]] = []
        self.close_calls = 0

    def process(self, text, progress_callback=None, stream_callback=None, attachment_ids=()):
        self.calls.append(text)
        self.attachment_calls.append(tuple(attachment_ids))
        self.settings_seen.append((getattr(self, "selected_model", None), getattr(self, "selected_effort", None)))
        self.session.messages.append(
            {
                "role": "user",
                "content": text,
                "attachment_refs": [
                    {
                        "attachment_id": attachment_id,
                        "conversation_id": self.conversation_scope.conversation_id,
                        "display_name": f"{attachment_id}.txt",
                        "mime_type": "text/plain",
                        "size_bytes": 1,
                        "sha256": "a" * 64,
                        "source": "picker",
                        "extraction_status": "pending",
                        "created_at": "2026-07-16T12:00:00Z",
                        "source_path": rf"C:\private\{attachment_id}.txt",
                    }
                    for attachment_id in attachment_ids
                ],
            }
        )
        self.started.set()
        if text == "FAIL":
            raise RuntimeError("fallo simulado")
        if self.gate is not None:
            self.gate.wait(3)
        if stream_callback is not None:
            stream_callback(f"token:{self.conversation_scope.conversation_id}")
        if text.startswith("/approve") or text == "/deny" or text == "token-a":
            self.pending_plan = None
        return f"message:{self.conversation_scope.conversation_id}"

    def close(self):
        self.close_calls += 1


class _Attachments:
    def __init__(self) -> None:
        self.stage_items: list[tuple[dict[str, object], ...]] = []
        self.operation_ids: list[str] = []

    def stage(self, scope, items, *, operation_id, progress, cancel_event):
        self.operation_ids.append(operation_id)
        self.stage_items.append(tuple(dict(item) for item in items))
        results = []
        for index, item in enumerate(items):
            progress(
                {
                    "item_index": index,
                    "name": Path(str(item["source_path"])).name,
                    "status": "copying",
                }
            )
            if cancel_event.is_set():
                raise RuntimeError("cancelled")
            results.append(
                _AttachmentRef(
                    f"attachment-{index}",
                    scope.conversation_id,
                    Path(str(item["source_path"])).name,
                    "text/plain",
                    1,
                    f"{index + 1:064x}",
                    str(item["source"]),
                    "pending",
                    "2026-07-16T12:00:00Z",
                )
            )
        return results

    def remove(self, scope, attachment_id):
        return _Summary(scope.conversation_id, attachment_id)

    def thumbnail(self, scope, attachment_id, *, max_bytes):
        return {"mime_type": "image/png", "data_base64": b64encode(b"png").decode("ascii")}

    def open(self, scope, attachment_id):
        return None

    def reveal(self, scope, attachment_id):
        return None

    def extraction(self, scope, attachment_id):
        return {"status": "ready", "text": "contenido"}


class _ModelSettings:
    def __init__(self) -> None:
        self.models: dict[str, str] = {}
        self.efforts: dict[str, object] = {}

    def list_models(self, scope):
        return ({"model_id": "model-a", "name": "Model A"},)

    def set_model(self, scope, model_id):
        self.models[scope.conversation_id] = model_id
        return {"model_id": model_id, "name": model_id}

    def set_effort(self, scope, effort):
        self.efforts[scope.conversation_id] = effort
        return effort

    def sync_engine(self, engine, scope):
        engine.selected_model = self.models.get(scope.conversation_id)
        effort = self.efforts.get(scope.conversation_id)
        engine.selected_effort = getattr(effort, "value", None)


class _CredentialSettings:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def list_credentials(self, scope):
        return tuple(
            {
                "name": name,
                "hint": "****",
                "storage": "keyring",
                "source": "store",
                "updated_at": "2026-01-01T00:00:00Z",
                "profiles": ["cloud"],
            }
            for name in sorted(self.values)
        )

    def set_credential(self, scope, name, secret):
        self.values[name] = secret
        return {"name": name}

    def delete_credential(self, scope, name):
        return self.values.pop(name, None) is not None


def _mux(
    tmp_path: Path,
    *,
    gates=None,
    attachments=None,
    state=None,
    catalog_active="a",
    catalog=None,
    model_settings=None,
    credentials=None,
):
    catalog = catalog or _Catalog(tmp_path)
    catalog.active_id = catalog_active
    engines: dict[str, _Engine] = {}
    factory_calls: list[str] = []

    def factory(conversation_id):
        factory_calls.append(conversation_id)
        engine = _Engine(catalog.scope_for(conversation_id), (gates or {}).get(conversation_id))
        engines[conversation_id] = engine
        return engine

    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        factory,
        emitted.append,
        initial_conversation_id="a",
        lifecycle=catalog,
        attachments=attachments,
        model_settings=model_settings,
        credentials=credentials,
        state_port=state,
    )
    return mux, emitted, engines, catalog, factory_calls


def test_credentials_never_echo_secret_and_only_publish_safe_metadata(tmp_path: Path) -> None:
    credentials = _CredentialSettings()
    mux, emitted, _, _, _ = _mux(tmp_path, credentials=credentials)

    secret = "sk-live-secret-value-123456"
    mux.handle(
        {
            "type": "credentials.set",
            "id": "credential-set",
            "conversation_id": "a",
            "credential_name": "OPENAI_API_KEY",
            "secret": secret,
        }
    )

    assert credentials.values == {"OPENAI_API_KEY": secret}
    serialized = str(emitted)
    assert secret not in serialized
    assert any(event["type"] == "credential.changed" and event["action"] == "saved" for event in emitted)
    catalog = next(event for event in emitted if event["type"] == "credentials.catalog")
    assert catalog["credentials"] == [
        {
            "name": "OPENAI_API_KEY",
            "hint": "",
            "storage": "keyring",
            "source": "store",
            "updated_at": "2026-01-01T00:00:00Z",
            "profiles": ["cloud"],
        }
    ]


def test_two_simultaneous_streams_never_cross_talk_when_active_changes(tmp_path: Path) -> None:
    gates = {"a": threading.Event(), "b": threading.Event()}
    mux, emitted, engines, _, _ = _mux(tmp_path, gates=gates)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "A"})
    mux.handle({"type": "chat", "id": 2, "conversation_id": "b", "text": "B"})
    assert engines["a"].started.wait(1)
    assert engines["b"].started.wait(1)

    mux.handle({"type": "conversation.activate", "id": 3, "conversation_id": "b"})
    gates["a"].set()
    gates["b"].set()
    mux.wait(2)

    streamed = [event for event in emitted if event["type"] in {"token", "message", "turn.end"}]
    assert {event["conversation_id"] for event in streamed} == {"a", "b"}
    for event in streamed:
        if "text" in event:
            assert event["conversation_id"] in event["text"]
    assert mux.active_conversation_id == "b"


def test_hello_matches_f5_ready_exactly_and_capacity_is_separate(tmp_path: Path) -> None:
    mux, emitted, _, _, _ = _mux(tmp_path)
    mux.handle({"type": "hello", "id": 1})

    ready = next(event for event in emitted if event["type"] == "ready")
    assert ready["capabilities"] == {
        "streaming": True,
        "network": False,
        "processing": "threaded_cancelable",
        "core": {
            "requests": sorted(protocol.CORE_REQUEST_TYPES),
            "events": sorted(protocol.CORE_EVENT_TYPES),
        },
        "features": {
            **protocol.ANNOUNCED_FEATURES,
            "approvals": 1,
            "code_graph": 1,
            "response_modes": 1,
            "project_cloud_policy": 1,
            "isolation_settings": 1,
            "review": 1,
            "missions_view": 1,
            "mission_catalog": 1,
            "mission_extras": 1,
            "process_output": 1,
            "memory_view": 1,
            "history_view": 1,
            "observability_view": 1,
            "library_view": 1,
            "library_actions": 1,
            "diagnostics_view": 1,
            "diagnostics_actions": 1,
            "model_management": 1,
            "release_channel": 1,
            "memory_actions": 1,
            "mission_controls": 1,
            "plugin_management": 1,
            "approval_controls": 1,
        },
    }
    assert any(event == {"type": "parallelism.changed", "parallelism": mux.pool.parallelism} for event in emitted)


@pytest.mark.parametrize(
    "payload",
    [
        "{broken",
        '{"schema":"wrong","version":1,"state":{}}',
        '{"schema":"nexo.desktop_bridge.runtime","version":1,"state":{"parallelism":true}}',
        '{"schema":"nexo.desktop_bridge.runtime","version":1,"state":{"active":[{"conversation_id":"a","operation_id":"bad id"}]}}',
    ],
)
def test_file_bridge_state_corruption_fails_closed_without_overwrite(tmp_path: Path, payload: str) -> None:
    state = FileBridgeStatePort(tmp_path)
    state.path.write_text(payload, encoding="utf-8")

    with pytest.raises(ValueError):
        BridgeMultiplexer(
            lambda conversation_id: (_ for _ in ()).throw(AssertionError(conversation_id)),
            lambda event: None,
            initial_conversation_id="a",
            state_port=state,
        )

    assert state.path.read_text(encoding="utf-8") == payload


def test_approval_is_bound_to_conversation_and_turn(tmp_path: Path) -> None:
    mux, emitted, engines, _, _ = _mux(tmp_path)
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})
    engines["a"].pending_plan = SimpleNamespace(
        confirmation_policy="confirm_strict",
        confirmation_token="token-a",
        summary="plan A",
    )
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "plan"})
    mux.wait(1)
    approval = next(event for event in emitted if event["type"] == "approval")

    mux.handle(
        {
            "type": "approve",
            "id": 2,
            "conversation_id": "b",
            "turn_id": approval["turn_id"],
            "token": "token-a",
        }
    )
    assert engines.get("b") is not None
    assert engines["b"].calls == []
    assert engines["a"].calls == ["plan"]

    mux.handle(
        {
            "type": "approve",
            "id": 3,
            "conversation_id": "a",
            "turn_id": approval["turn_id"],
            "token": "token-a",
        }
    )
    mux.wait(1)
    assert engines["a"].calls == ["plan", "token-a"]


def test_stale_approval_cannot_apply_replaced_pending(tmp_path: Path) -> None:
    mux, emitted, engines, _, _ = _mux(tmp_path)
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})
    engines["a"].pending_plan = SimpleNamespace(
        confirmation_policy="confirm_strict",
        confirmation_token="old-token",
        summary="P1",
    )
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "plan"})
    mux.wait(1)
    approval = next(event for event in emitted if event["type"] == "approval")
    engines["a"].pending_plan = SimpleNamespace(
        confirmation_policy="confirm_strict",
        confirmation_token="new-token",
        summary="P2",
    )

    mux.handle(
        {
            "type": "approve",
            "id": 2,
            "conversation_id": "a",
            "turn_id": approval["turn_id"],
            "token": "old-token",
        }
    )
    assert engines["a"].calls == ["plan"]
    assert any("solicitud pendiente cambio" in event.get("message", "") for event in emitted)


def test_queue_limit_is_mutable_and_activation_does_not_cancel(tmp_path: Path) -> None:
    gates = {"a": threading.Event(), "b": threading.Event()}
    mux, emitted, engines, _, _ = _mux(tmp_path, gates=gates)
    mux.handle({"type": "parallelism.set", "id": 0, "parallelism": 1})
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "A"})
    mux.handle({"type": "chat", "id": 2, "conversation_id": "b", "text": "B"})
    assert engines["a"].started.wait(1)
    assert engines["b"].started.is_set() is False
    assert any(event["type"] == "queued_position" and event["conversation_id"] == "b" for event in emitted)

    mux.handle({"type": "conversation.activate", "id": 3, "conversation_id": "b"})
    assert gates["a"].is_set() is False
    mux.handle({"type": "parallelism.set", "id": 4, "parallelism": 2})
    assert engines["b"].started.wait(1)
    gates["a"].set()
    gates["b"].set()
    mux.wait(2)


def test_attachment_only_uses_ids_and_legacy_absolute_path_never_reaches_engine(tmp_path: Path) -> None:
    attachments = _Attachments()
    mux, emitted, engines, _, _ = _mux(tmp_path, attachments=attachments)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "", "attachment_ids": ["att-1"]})
    mux.wait(1)
    assert engines["a"].calls == [""]
    assert engines["a"].attachment_calls == [("att-1",)]

    mux.handle(
        {
            "type": "chat",
            "id": 2,
            "conversation_id": "a",
            "text": "",
            "attachments": [r"C:\\Users\\victim\\secret.txt"],
        }
    )
    assert engines["a"].calls == [""]
    assert any("legacy" in event.get("message", "") for event in emitted if event["type"] == "error")


def test_missing_or_unknown_conversation_never_calls_factory(tmp_path: Path) -> None:
    mux, emitted, _, _, factory_calls = _mux(tmp_path)
    mux.handle({"type": "chat", "id": 1, "text": "missing"})
    mux.handle({"type": "chat", "id": 2, "conversation_id": "forged", "text": "unknown"})
    assert factory_calls == []
    assert len([event for event in emitted if event["type"] == "error"]) == 2


def test_delete_without_exact_confirmation_never_stops_anything(tmp_path: Path) -> None:
    gates = {"b": threading.Event()}
    mux, emitted, engines, catalog, _ = _mux(tmp_path, gates=gates)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "b", "text": "run"})
    assert engines["b"].started.wait(1)
    mux.handle(
        {
            "type": "conversation.delete",
            "id": 2,
            "conversation_id": "b",
            "confirmation": "borrar",
            "expected_updated_at": "u1",
        }
    )
    assert catalog.deleted == []
    assert mux.pool.has_operation("b")
    assert any("confirmation debe ser exactamente" in event.get("message", "") for event in emitted)
    gates["b"].set()
    mux.wait(1)


def test_restart_reports_interrupted_without_reexecuting_factory(tmp_path: Path) -> None:
    state = MemoryBridgeStatePort(
        {
            "active_conversation_id": "b",
            "parallelism": 1,
            "active": [{"conversation_id": "a", "operation_id": "t9"}],
            "queued": [{"conversation_id": "b", "operation_id": "t4", "position": 1}],
        }
    )
    mux, emitted, _, _, factory_calls = _mux(tmp_path, state=state, catalog_active="b")
    mux.handle({"type": "hello", "id": 1})

    recovery = [event for event in emitted if event["type"] == "runtime.status" and event.get("recovery")]
    assert {(event["conversation_id"], event["status"]) for event in recovery} == {
        ("a", protocol.RUNTIME_INTERRUPTED),
        ("b", protocol.RUNTIME_INTERRUPTED),
    }
    assert mux.active_conversation_id == "b"
    assert mux.pool.parallelism == 1
    assert factory_calls == []


def test_delete_requires_exact_spanish_confirmation_and_catalog_precondition(tmp_path: Path) -> None:
    mux, emitted, _, catalog, _ = _mux(tmp_path)
    base = {"type": "conversation.delete", "conversation_id": "c"}
    mux.handle({**base, "id": 1})
    mux.handle(
        {
            **base,
            "id": 2,
            "confirmation": "delete c",
            "expected_updated_at": "u1",
        }
    )
    mux.handle({**base, "id": 3, "confirmation": "borrar c"})
    assert catalog.delete_calls == []

    mux.handle(
        {
            **base,
            "id": 4,
            "confirmation": "borrar c",
            "expected_updated_at": "u1",
        }
    )
    assert catalog.delete_calls == [("c", True, "u1")]
    assert any(event["type"] == "conversation.deleted" for event in emitted)


def test_create_is_atomic_active_and_does_not_cancel_previous_runtime(tmp_path: Path) -> None:
    gate = threading.Event()
    state = MemoryBridgeStatePort()
    mux, emitted, engines, catalog, _ = _mux(tmp_path, gates={"a": gate}, state=state)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "trabajo anterior"})
    assert engines["a"].started.wait(1)

    mux.handle({"type": "conversation.create", "id": 2, "title": "Nueva"})
    created_id = catalog.active_id
    assert created_id is not None and created_id.startswith("new-")
    assert mux.active_conversation_id == created_id
    assert state.load()["active_conversation_id"] == created_id
    assert gate.is_set() is False
    changed = [event for event in emitted if event["type"] == "conversation.changed"]
    assert any(event["conversation_id"] == created_id and event["change"] == "created" for event in changed)
    catalogs = [event for event in emitted if event["type"] == "conversation.catalog"]
    assert catalogs[-1]["active_conversation_id"] == created_id
    gate.set()
    mux.wait(1)


def test_first_text_title_is_stable_and_isolated_per_conversation(tmp_path: Path) -> None:
    attachments = _Attachments()
    mux, _, _, catalog, _ = _mux(tmp_path, attachments=attachments)
    mux.handle(
        {
            "type": "chat",
            "id": 1,
            "conversation_id": "a",
            "text": "",
            "attachment_ids": ["att-a"],
        }
    )
    mux.wait(1)
    assert catalog.title_calls == []

    mux.handle({"type": "chat", "id": 2, "conversation_id": "a", "text": "Primer titulo A"})
    mux.wait(1)
    mux.handle({"type": "chat", "id": 3, "conversation_id": "a", "text": "No regenerar A"})
    mux.handle({"type": "chat", "id": 4, "conversation_id": "b", "text": "Primer titulo B"})
    mux.wait(1)
    assert catalog.title_calls == [("a", "Primer titulo A"), ("b", "Primer titulo B")]
    assert catalog.titles["a"] == "Primer titulo A"
    assert catalog.titles["b"] == "Primer titulo B"


def test_catalog_active_wins_over_stale_bridge_state_without_ghost_engine(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    catalog.active_id = "b"
    state = MemoryBridgeStatePort({"active_conversation_id": "desktop-default", "parallelism": 2})
    factory_calls: list[str] = []
    emitted: list[dict] = []

    def factory(conversation_id):
        factory_calls.append(conversation_id)
        return _Engine(catalog.scope_for(conversation_id))

    mux = BridgeMultiplexer(
        factory,
        emitted.append,
        initial_conversation_id="desktop-default",
        lifecycle=catalog,
        state_port=state,
    )
    mux.handle({"type": "hello", "id": 1})
    assert mux.active_conversation_id == "b"
    assert factory_calls == []
    catalog_event = next(event for event in emitted if event["type"] == "conversation.catalog")
    assert catalog_event["active_conversation_id"] == "b"
    assert {item["conversation_id"] for item in catalog_event["conversations"]} == {"a", "b"}

    mux.handle({"type": "conversation.get", "id": 2, "conversation_id": "desktop-default"})
    assert factory_calls == []
    assert any("desconocida" in event.get("message", "") for event in emitted)


def test_pool_snapshot_and_terminal_runtime_states_are_persisted_in_catalog(tmp_path: Path) -> None:
    gates = {name: threading.Event() for name in ("a", "b", "c")}
    mux, emitted, engines, catalog, _ = _mux(tmp_path, gates=gates)
    mux.handle({"type": "parallelism.set", "id": 0, "parallelism": 1})
    for index, conversation_id in enumerate(("a", "b", "c"), start=1):
        mux.handle(
            {
                "type": "chat",
                "id": index,
                "conversation_id": conversation_id,
                "text": conversation_id,
            }
        )
    assert engines["a"].started.wait(1)
    assert catalog.runtime["a"] == (protocol.RUNTIME_RUNNING, None)
    assert catalog.runtime["b"] == (protocol.RUNTIME_QUEUED, 1)
    assert catalog.runtime["c"] == (protocol.RUNTIME_QUEUED, 2)

    gates["a"].set()
    assert engines["b"].started.wait(1)
    assert catalog.runtime["c"] == (protocol.RUNTIME_QUEUED, 1)
    assert any(
        event["type"] == "queued_position" and event["conversation_id"] == "c" and event["position"] == 1
        for event in emitted
    )
    gates["b"].set()
    gates["c"].set()
    mux.wait(2)

    engines["a"].pending_plan = SimpleNamespace(
        confirmation_policy="confirm",
        confirmation_token="",
        summary="pendiente",
    )
    mux.handle({"type": "chat", "id": 10, "conversation_id": "a", "text": "approval"})
    mux.wait(1)
    assert catalog.runtime["a"][0] == protocol.RUNTIME_AWAITING_APPROVAL

    mux.handle({"type": "chat", "id": 11, "conversation_id": "b", "text": "FAIL"})
    mux.wait(1)
    assert catalog.runtime["b"][0] == protocol.RUNTIME_FAILED
    mux.handle({"type": "conversation.list", "id": 12})
    last_catalog = [event for event in emitted if event["type"] == "conversation.catalog"][-1]
    listed = {item["conversation_id"]: item["runtime_status"] for item in last_catalog["conversations"]}
    assert listed["a"] == protocol.RUNTIME_AWAITING_APPROVAL
    assert listed["b"] == protocol.RUNTIME_FAILED


class _BlockingBatchAttachments(_Attachments):
    def __init__(self) -> None:
        super().__init__()
        self.midpoint = threading.Event()
        self.cleaned = threading.Event()
        self.partial: list[str] = []

    def stage(self, scope, items, *, operation_id, progress, cancel_event):
        self.operation_ids.append(operation_id)
        try:
            for index, item in enumerate(items):
                self.partial.append(str(item["source_path"]))
                progress(
                    {
                        "item_index": index,
                        "name": str(item["source_path"]),
                        "status": "copying",
                    }
                )
                if index == 1:
                    self.midpoint.set()
                    while not cancel_event.wait(0.01):
                        pass
                    raise RuntimeError(r"cancelled C:\private\partial.tmp")
            return [_Summary(scope.conversation_id, str(index)) for index, _ in enumerate(items)]
        finally:
            if cancel_event.is_set():
                self.partial.clear()
                self.cleaned.set()


def _stage_request(conversation_id: str, operation_id: str, paths: list[Path]) -> dict:
    return {
        "type": "attachment.stage",
        "id": operation_id,
        "operation_id": operation_id,
        "conversation_id": conversation_id,
        "items": [{"source_path": str(path.resolve()), "source": "picker"} for path in paths],
    }


def test_attachment_batch_dedup_and_exact_correlation(tmp_path: Path) -> None:
    attachments = _Attachments()
    mux, emitted, _, _, _ = _mux(tmp_path, attachments=attachments)
    paths = [tmp_path / "one.txt", tmp_path / "two.txt", tmp_path / "one.txt", tmp_path / "three.txt"]
    mux.handle(_stage_request("a", "stage-a-1", paths))
    mux.wait(1)

    progress = [event for event in emitted if event["type"] == "attachment.progress"]
    result = next(event for event in emitted if event["type"] == "attachment.staged")
    assert len(progress) == 3
    assert len(result["attachments"]) == 3
    assert {event["id"] for event in progress} == {"stage-a-1"}
    server_operation_id = result["operation_id"]
    assert protocol.validate_operation_id(server_operation_id) == server_operation_id
    assert server_operation_id != "stage-a-1"
    assert {event["operation_id"] for event in progress} == {server_operation_id}
    assert result["id"] == "stage-a-1"
    assert attachments.operation_ids == [server_operation_id]
    assert all("/" not in event["progress"].get("name", "") for event in progress)


def test_attachment_stage_cancel_rolls_back_and_other_conversation_responds(tmp_path: Path) -> None:
    attachments = _BlockingBatchAttachments()
    mux, emitted, engines, _, _ = _mux(tmp_path, attachments=attachments)
    started_at = time.monotonic()
    mux.handle(_stage_request("a", "batch-cancel-1", [tmp_path / f"{index}.txt" for index in range(3)]))
    assert time.monotonic() - started_at < 0.5
    assert attachments.midpoint.wait(1)
    operation_id = next(
        event["operation_id"] for event in emitted if event["type"] == "ack" and event.get("id") == "batch-cancel-1"
    )

    mux.handle({"type": "chat", "id": 2, "conversation_id": "b", "text": "B sigue"})
    assert engines["b"].started.wait(1)
    mux.handle(
        {
            "type": "attachment.cancel",
            "id": "batch-cancel-1",
            "operation_id": operation_id,
            "conversation_id": "b",
        }
    )
    assert attachments.cleaned.is_set() is False
    mux.handle(
        {
            "type": "attachment.cancel",
            "id": "batch-cancel-1",
            "operation_id": operation_id,
            "conversation_id": "a",
        }
    )
    assert attachments.cleaned.wait(1)
    mux.wait(1)
    assert attachments.partial == []
    assert not any(event["type"] == "attachment.staged" for event in emitted)
    cancelled = next(event for event in emitted if event["type"] == "error" and event.get("code") == "cancelled")
    assert cancelled["id"] == "batch-cancel-1"
    assert cancelled["operation_id"] == operation_id
    assert "private" not in cancelled["message"]


def test_attachment_operation_ids_are_server_owned_and_reject_cross_owner(tmp_path: Path) -> None:
    attachments = _BlockingBatchAttachments()
    mux, emitted, _, _, _ = _mux(tmp_path, attachments=attachments)
    request = _stage_request("a", "same-op", [tmp_path / "one", tmp_path / "two"])
    mux.handle(request)
    assert attachments.midpoint.wait(1)
    operation_id = next(
        event["operation_id"] for event in emitted if event["type"] == "ack" and event.get("id") == "same-op"
    )
    mux.handle(
        {
            "type": "attachment.cancel",
            "id": "cancel-from-b",
            "operation_id": operation_id,
            "conversation_id": "b",
        }
    )
    assert any(
        event["type"] == "error" and event.get("id") == "cancel-from-b" and event.get("operation_id") == operation_id
        for event in emitted
    )
    assert operation_id != request["operation_id"]
    mux.handle(
        {
            "type": "attachment.cancel",
            "id": "same-op",
            "operation_id": operation_id,
            "conversation_id": "a",
        }
    )
    assert attachments.cleaned.wait(1)


class _OwnedAttachments(_Attachments):
    def _check(self, scope, attachment_id):
        if attachment_id.endswith("-b") and scope.conversation_id != "b":
            raise PermissionError(r"C:\private\owned-by-b.txt")
        if attachment_id.startswith("missing"):
            raise FileNotFoundError(r"C:\private\missing.txt")

    def thumbnail(self, scope, attachment_id, *, max_bytes):
        self._check(scope, attachment_id)
        size = max_bytes + 1 if attachment_id.startswith("huge") else 3
        return {"mime_type": "image/png", "data_base64": b64encode(b"x" * size).decode("ascii")}

    def open(self, scope, attachment_id):
        self._check(scope, attachment_id)

    def reveal(self, scope, attachment_id):
        self._check(scope, attachment_id)

    def extraction(self, scope, attachment_id):
        self._check(scope, attachment_id)
        if attachment_id.startswith("leak"):
            return {"source_path": r"C:\private\secret.txt", "status": "ready"}
        return {"status": "ready", "text": "ok"}


def test_attachment_id_actions_are_scoped_bounded_and_never_return_paths(tmp_path: Path) -> None:
    mux, emitted, _, _, _ = _mux(tmp_path, attachments=_OwnedAttachments())
    requests = [
        ("attachment.thumbnail", "ok-a"),
        ("attachment.open", "ok-a"),
        ("attachment.reveal", "ok-a"),
        ("attachment.extraction", "ok-a"),
        ("attachment.thumbnail", "owned-b"),
        ("attachment.thumbnail", "missing-a"),
        ("attachment.thumbnail", "huge-a"),
        ("attachment.extraction", "leak-a"),
        ("attachment.open", "bad/path"),
    ]
    for index, (rtype, attachment_id) in enumerate(requests):
        mux.handle(
            {
                "type": rtype,
                "id": index,
                "conversation_id": "a",
                "attachment_id": attachment_id,
            }
        )
    success_types = {event["type"] for event in emitted}
    assert {
        "attachment.thumbnail.result",
        "attachment.opened",
        "attachment.revealed",
        "attachment.extraction.result",
    } <= success_types
    rendered = str(emitted)
    assert "C:\\private" not in rendered
    assert "file://" not in rendered
    assert sum(event["type"] == "error" for event in emitted) == 5


def test_structured_attachment_ids_reach_engine_and_history_keeps_safe_refs(tmp_path: Path) -> None:
    mux, emitted, engines, _, _ = _mux(tmp_path, attachments=_Attachments())
    mux.handle(
        {
            "type": "chat",
            "id": 1,
            "conversation_id": "a",
            "text": "",
            "attachment_ids": ["att-1", "att-2"],
        }
    )
    mux.wait(1)
    mux.handle({"type": "conversation.get", "id": 2, "conversation_id": "a"})
    assert engines["a"].attachment_calls == [("att-1", "att-2")]
    history = [event for event in emitted if event["type"] == "conversation.history"][-1]
    user = history["messages"][0]
    assert user["content"] == ""
    assert [ref["attachment_id"] for ref in user["attachment_refs"]] == ["att-1", "att-2"]
    assert "path" not in str(user).casefold()
    assert "C:\\private" not in str(history)


def test_stage_items_require_and_preserve_source_origin(tmp_path: Path) -> None:
    attachments = _Attachments()
    mux, emitted, _, _, _ = _mux(tmp_path, attachments=attachments)
    invalid = _stage_request("a", "origin-invalid", [tmp_path / "one"])
    del invalid["items"][0]["source"]
    mux.handle(invalid)
    assert attachments.stage_items == []
    assert any("source_path y source" in event.get("message", "") for event in emitted)

    valid = _stage_request("a", "origin-valid", [tmp_path / "one"])
    valid["items"][0]["source"] = "drop"
    mux.handle(valid)
    mux.wait(1)
    assert attachments.stage_items[0][0]["source"] == "drop"


def test_runtime_summary_updated_at_is_visible_and_allows_later_delete(tmp_path: Path) -> None:
    mux, emitted, _, catalog, _ = _mux(tmp_path)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "b", "text": "trabajo"})
    mux.wait(1)
    runtime_changes = [
        event
        for event in emitted
        if event["type"] == "conversation.changed" and event["conversation_id"] == "b" and event["change"] == "runtime"
    ]
    latest = runtime_changes[-1]["conversation"]
    assert latest["runtime_status"] == protocol.RUNTIME_IDLE
    assert latest["updated_at"] == f"u{catalog.versions['b']}"
    mux.handle(
        {
            "type": "conversation.delete",
            "id": 2,
            "conversation_id": "b",
            "confirmation": "borrar b",
            "expected_updated_at": latest["updated_at"],
        }
    )
    assert catalog.deleted == ["b"]


def test_archive_active_reconciles_to_existing_or_new_conversation(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    mux, emitted, engines, catalog, _ = _mux(tmp_path, catalog=catalog)
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})
    retired = mux._sessions["a"]  # noqa: SLF001
    mux.handle({"type": "conversation.archive", "id": 1, "conversation_id": "a"})
    assert mux.active_conversation_id == "b"
    assert "a" not in mux._sessions  # noqa: SLF001
    assert engines["a"].close_calls == 1
    event_count = len(emitted)
    retired._emit({"type": "token", "turn_id": "late", "draft_seq": 0, "text": "late"})  # noqa: SLF001
    assert len(emitted) == event_count
    first_catalog = [event for event in emitted if event["type"] == "conversation.catalog"][-1]
    assert first_catalog["active_conversation_id"] == "b"
    assert next(item for item in first_catalog["conversations"] if item["conversation_id"] == "a")["archived"]

    single = _Catalog(tmp_path / "single", ids=("only",))
    mux2, emitted2, _, single, _ = _mux(tmp_path / "single", catalog=single, catalog_active="only")
    mux2.handle({"type": "conversation.archive", "id": 2, "conversation_id": "only"})
    assert mux2.active_conversation_id.startswith("new-")
    last_catalog = [event for event in emitted2 if event["type"] == "conversation.catalog"][-1]
    assert last_catalog["active_conversation_id"] == mux2.active_conversation_id
    assert any(item["conversation_id"] == "only" and item["archived"] for item in last_catalog["conversations"])


def test_restore_with_only_archived_summaries_creates_active_but_keeps_sidebar(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    catalog.archived.update({"a", "b"})
    catalog.active_id = None
    emitted: list[dict] = []
    factory_calls: list[str] = []
    mux = BridgeMultiplexer(
        lambda conversation_id: factory_calls.append(conversation_id),
        emitted.append,
        initial_conversation_id="desktop-default",
        lifecycle=catalog,
    )
    mux.handle({"type": "hello", "id": 1})
    assert mux.active_conversation_id.startswith("new-")
    assert factory_calls == []
    sidebar = next(event for event in emitted if event["type"] == "conversation.catalog")
    assert {item["conversation_id"] for item in sidebar["conversations"]} == {
        "a",
        "b",
        mux.active_conversation_id,
    }


def test_model_and_effort_changes_refresh_already_open_engine(tmp_path: Path) -> None:
    settings = _ModelSettings()
    mux, emitted, engines, _, _ = _mux(tmp_path, model_settings=settings)
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})
    mux.handle(
        {
            "type": "model.set",
            "id": 1,
            "conversation_id": "a",
            "model_id": "model-a",
        }
    )
    mux.handle(
        {
            "type": "effort.set",
            "id": 2,
            "conversation_id": "a",
            "effort": "high",
        }
    )
    mux.handle({"type": "chat", "id": 3, "conversation_id": "a", "text": "usa settings"})
    mux.wait(1)
    assert engines["a"].settings_seen[-1] == ("model-a", "high")
    assert any(event["type"] == "model.changed" for event in emitted)
    assert any(event["type"] == "effort.changed" for event in emitted)

    mux.handle(
        {
            "type": "model.set",
            "id": 4,
            "conversation_id": "a",
            "model": "legacy-field",
        }
    )
    assert engines["a"].settings_seen[-1] == ("model-a", "high")
    assert any("model_id" in event.get("message", "") for event in emitted if event["type"] == "error")


def test_model_list_creates_and_syncs_conversation_engine_first(tmp_path: Path) -> None:
    settings = _ModelSettings()
    settings.models["b"] = "model-b"
    mux, emitted, engines, _, factory_calls = _mux(tmp_path, model_settings=settings)
    mux.handle({"type": "model.list", "id": 1, "conversation_id": "b"})
    assert factory_calls == ["b"]
    assert engines["b"].selected_model == "model-b"
    assert any(event["type"] == "model.catalog" and event["conversation_id"] == "b" for event in emitted)


def test_delete_retires_session_before_catalog_purge(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    catalog.active_id = "a"
    closed = threading.Event()

    class _CloseEngine(_Engine):
        def close(self):
            super().close()
            closed.set()

    original_delete = catalog.delete

    def delete(conversation_id, *, confirmed, expected_updated_at):
        assert closed.is_set()
        original_delete(
            conversation_id,
            confirmed=confirmed,
            expected_updated_at=expected_updated_at,
        )

    catalog.delete = delete
    engines: dict[str, _CloseEngine] = {}

    def factory(conversation_id):
        engine = _CloseEngine(catalog.scope_for(conversation_id))
        engines[conversation_id] = engine
        return engine

    emitted: list[dict] = []
    mux = BridgeMultiplexer(factory, emitted.append, initial_conversation_id="a", lifecycle=catalog)
    mux.handle({"type": "conversation.get", "id": 1, "conversation_id": "b"})
    latest = next(item for item in catalog.list_summaries() if item.conversation_id == "b")
    mux.handle(
        {
            "type": "conversation.delete",
            "id": 2,
            "conversation_id": "b",
            "confirmation": "borrar b",
            "expected_updated_at": latest.updated_at,
        }
    )
    assert "b" not in mux._sessions  # noqa: SLF001
    assert engines["b"].close_calls == 1
    assert catalog.deleted == ["b"]


def test_out_of_order_pool_snapshots_never_roll_catalog_back(tmp_path: Path) -> None:
    mux, _, _, catalog, _ = _mux(tmp_path)
    mux._on_pool_change(  # noqa: SLF001 - probe determinista del callback concurrente
        PoolSnapshot(
            2,
            ({"conversation_id": "a", "operation_id": "op-a"},),
            (),
            (),
            revision=2,
        )
    )
    assert catalog.runtime["a"] == (protocol.RUNTIME_RUNNING, None)
    mux._on_pool_change(  # noqa: SLF001
        PoolSnapshot(2, (), (), (), revision=1)
    )
    assert catalog.runtime["a"] == (protocol.RUNTIME_RUNNING, None)


def test_shutdown_racing_blocked_engine_factory_closes_late_engine(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    late_engine = _Engine(catalog.scope_for("b"))

    def factory(conversation_id):
        assert conversation_id == "b"
        entered.set()
        release.wait(2)
        return late_engine

    mux = BridgeMultiplexer(
        factory,
        lambda event: None,
        initial_conversation_id="a",
        lifecycle=catalog,
    )
    caller = threading.Thread(target=lambda: mux.handle({"type": "conversation.get", "id": 1, "conversation_id": "b"}))
    caller.start()
    assert entered.wait(1)
    mux.close(timeout=0.1)
    release.set()
    caller.join(1)
    assert caller.is_alive() is False
    assert late_engine.close_calls == 1
    assert mux._sessions == {}  # noqa: SLF001


def test_product_deferred_factory_keeps_reader_available_for_shutdown(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    late_engine = _Engine(catalog.scope_for("b"))

    def factory(conversation_id):
        entered.set()
        release.wait(2)
        return late_engine

    mux = BridgeMultiplexer(
        factory,
        lambda event: None,
        initial_conversation_id="a",
        lifecycle=catalog,
        defer_engine_creation=True,
    )
    started_at = time.monotonic()
    mux.handle({"type": "conversation.get", "id": 1, "conversation_id": "b"})
    assert time.monotonic() - started_at < 0.2
    assert entered.wait(1)
    close_started = time.monotonic()
    mux.close(timeout=0.01)
    assert time.monotonic() - close_started < 0.2
    release.set()
    deadline = time.monotonic() + 1
    while late_engine.close_calls == 0 and time.monotonic() < deadline:
        threading.Event().wait(0.01)
    assert late_engine.close_calls == 1


def test_failing_state_port_never_creates_ghost_operation_or_breaks_shutdown(tmp_path: Path) -> None:
    class _FailState:
        def load(self):
            return {}

        def save(self, state):
            raise OSError("disco simulado")

    mux, emitted, engines, _, _ = _mux(tmp_path, state=_FailState())
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "continua"})
    mux.wait(1)
    assert engines["a"].calls == ["continua"]
    assert mux.pool.state_for("a") == protocol.RUNTIME_IDLE
    assert any("persistir" in event.get("message", "") for event in emitted)
    mux.close()
    assert engines["a"].close_calls == 1


def test_attachment_refs_use_public_allowlist_for_stage_and_history(tmp_path: Path) -> None:
    class _LeakyAttachments(_Attachments):
        def stage(self, scope, items, *, operation_id, progress, cancel_event):
            progress({"item_index": 0, "name": str(items[0]["source_path"]), "status": "completed"})
            return (
                {
                    "attachment_id": "att-safe",
                    "conversation_id": scope.conversation_id,
                    "display_name": "secret.txt",
                    "mime_type": "text/plain",
                    "source": "picker",
                    "source_path": r"private\secret.txt",
                    "note": "token=sk-12345678901234567890",
                    "size_bytes": 4,
                    "sha256": "b" * 64,
                    "extraction_status": "extracted",
                    "created_at": "2026-07-16T12:00:00Z",
                    "media_type": "legacy/plain",
                    "kind": "legacy",
                    "status": "legacy",
                    "thumbnail_available": True,
                },
            )

    mux, emitted, engines, _, _ = _mux(tmp_path, attachments=_LeakyAttachments())
    request = _stage_request("a", "stage-safe-1", [tmp_path / "secret.txt"])
    request["items"][0]["source"] = "drop"
    mux.handle(request)
    mux.wait(1)
    staged = next(event for event in emitted if event["type"] == "attachment.staged")
    assert staged["attachments"] == [
        {
            "attachment_id": "att-safe",
            "conversation_id": "a",
            "display_name": "secret.txt",
            "mime_type": "text/plain",
            "size_bytes": 4,
            "sha256": "b" * 64,
            "source": "drop",
            "extraction_status": "extracted",
            "created_at": "2026-07-16T12:00:00Z",
        }
    ]

    mux.handle({"type": "chat", "id": 2, "conversation_id": "a", "text": "historial"})
    mux.wait(1)
    engines["a"].session.messages[0]["attachment_refs"] = [
        {
            "attachment_id": "att-safe",
            "conversation_id": "a",
            "display_name": "secret.txt",
            "mime_type": "text/plain",
            "size_bytes": 4,
            "sha256": "b" * 64,
            "source": "drop",
            "extraction_status": "extracted",
            "created_at": "2026-07-16T12:00:00Z",
            "relative_path": r"private\secret.txt",
            "metadata": {"secret": "sk-12345678901234567890"},
        },
        {
            "attachment_id": "att-forged",
            "conversation_id": "b",
            "display_name": "forged.txt",
            "mime_type": "text/plain",
            "size_bytes": 1,
            "sha256": "d" * 64,
            "source": "picker",
            "extraction_status": "pending",
            "created_at": "2026-07-16T12:00:00Z",
        },
    ]
    mux.handle({"type": "conversation.get", "id": 3, "conversation_id": "a"})
    history = [event for event in emitted if event["type"] == "conversation.history"][-1]
    rendered = repr(history)
    assert "secret.txt" in rendered
    assert "relative_path" not in rendered
    assert "metadata" not in rendered
    assert "sk-12345678901234567890" not in rendered
    ref = history["messages"][0]["attachment_refs"][0]
    assert len(history["messages"][0]["attachment_refs"]) == 1
    assert set(ref) == {
        "attachment_id",
        "conversation_id",
        "display_name",
        "mime_type",
        "size_bytes",
        "sha256",
        "source",
        "extraction_status",
        "created_at",
    }


def test_attachment_ref_dto_rejects_cross_owner_paths_and_invalid_scalars() -> None:
    valid = {
        "attachment_id": "att-1",
        "conversation_id": "a",
        "display_name": "one.txt",
        "mime_type": "text/plain",
        "size_bytes": 1,
        "sha256": "a" * 64,
        "source": "picker",
        "extraction_status": "pending",
        "created_at": "2026-07-16T12:00:00Z",
    }
    projected = events.safe_attachment_ref(valid, conversation_id="a")
    assert projected == valid
    invalid_values = (
        {**valid, "conversation_id": "b"},
        {**valid, "display_name": r"private\one.txt"},
        {**valid, "display_name": "token=abcdefghijk"},
        {**valid, "mime_type": "not-a-mime"},
        {**valid, "size_bytes": (1 << 53)},
        {**valid, "sha256": "bad"},
        {**valid, "source": "path"},
        {**valid, "extraction_status": "bad status"},
        {**valid, "created_at": "ayer"},
    )
    assert all(events.safe_attachment_ref(value, conversation_id="a") is None for value in invalid_values)


def test_attachment_stage_rejects_ref_owned_by_another_conversation(tmp_path: Path) -> None:
    class _ForgedAttachments(_Attachments):
        def stage(self, scope, items, *, operation_id, progress, cancel_event):
            return (
                {
                    "attachment_id": "att-forged",
                    "conversation_id": "b",
                    "display_name": "forged.txt",
                    "mime_type": "text/plain",
                    "size_bytes": 1,
                    "sha256": "a" * 64,
                    "source": "picker",
                    "extraction_status": "pending",
                    "created_at": "2026-07-16T12:00:00Z",
                    "source_path": r"C:\private\forged.txt",
                },
            )

    mux, emitted, _, _, _ = _mux(tmp_path, attachments=_ForgedAttachments())
    mux.handle(_stage_request("a", "forged-stage", [tmp_path / "forged.txt"]))
    mux.wait(1)
    assert not any(event["type"] == "attachment.staged" for event in emitted)
    failure = next(event for event in emitted if event.get("code") == "attachment_stage_failed")
    assert "private" not in repr(failure).casefold()


def test_archived_conversation_is_not_routable_until_restore(tmp_path: Path) -> None:
    attachments = _Attachments()
    settings = _ModelSettings()
    mux, emitted, engines, _, factory_calls = _mux(
        tmp_path,
        attachments=attachments,
        model_settings=settings,
    )
    mux.handle({"type": "conversation.archive", "id": 1, "conversation_id": "a"})
    mux.handle({"type": "chat", "id": 2, "conversation_id": "a", "text": "no ejecutar"})
    mux.handle(_stage_request("a", "archive-stage", [tmp_path / "a.txt"]))
    mux.handle({"type": "model.list", "id": 3, "conversation_id": "a"})
    assert "a" not in engines
    assert "a" not in factory_calls
    assert attachments.stage_items == []
    assert sum(event["type"] == "error" and event.get("conversation_id") == "a" for event in emitted) >= 3

    mux.handle({"type": "conversation.restore", "id": 4, "conversation_id": "a"})
    mux.handle({"type": "chat", "id": 5, "conversation_id": "a", "text": "restaurada"})
    mux.wait(1)
    assert engines["a"].calls == ["restaurada"]


def test_runtime_catalog_failure_retries_without_lying_to_list(tmp_path: Path) -> None:
    class _FlakyCatalog(_Catalog):
        def __init__(self, root):
            super().__init__(root)
            self.runtime_attempts = 0

        def set_runtime_status(self, conversation_id, *, runtime_status, queued_position):
            self.runtime_attempts += 1
            if runtime_status == protocol.RUNTIME_RUNNING and self.runtime_attempts == 1:
                raise OSError("catalogo ocupado")
            return super().set_runtime_status(
                conversation_id,
                runtime_status=runtime_status,
                queued_position=queued_position,
            )

    catalog = _FlakyCatalog(tmp_path)
    mux, emitted, _, _, _ = _mux(tmp_path, catalog=catalog)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "reintenta"})
    mux.wait(1)
    assert catalog.runtime_attempts >= 3
    assert catalog.runtime["a"] == (protocol.RUNTIME_IDLE, None)
    assert any(event.get("code") == "runtime_persistence_failed" for event in emitted)
    mux.handle({"type": "conversation.list", "id": 2})
    listed = [event for event in emitted if event["type"] == "conversation.catalog"][-1]
    item = next(item for item in listed["conversations"] if item["conversation_id"] == "a")
    assert item["runtime_status"] == protocol.RUNTIME_IDLE


def test_catalog_running_without_bridge_state_recovers_as_interrupted(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    catalog.runtime["a"] = (protocol.RUNTIME_RUNNING, None)
    emitted: list[dict] = []
    factory_calls: list[str] = []
    mux = BridgeMultiplexer(
        lambda conversation_id: factory_calls.append(conversation_id),
        emitted.append,
        initial_conversation_id="a",
        lifecycle=catalog,
        state_port=MemoryBridgeStatePort(),
    )
    mux.handle({"type": "hello", "id": 1})
    assert factory_calls == []
    assert catalog.runtime["a"] == (protocol.RUNTIME_INTERRUPTED, None)
    recovery = [event for event in emitted if event["type"] == "runtime.status" and event.get("recovery")]
    assert recovery[-1]["conversation_id"] == "a"
    assert recovery[-1]["status"] == protocol.RUNTIME_INTERRUPTED


def test_catalog_awaiting_restores_approval_binding_without_reexecution(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a",))
    catalog.runtime["a"] = (protocol.RUNTIME_AWAITING_APPROVAL, None)
    engine = _Engine(catalog.scope_for("a"))
    engine.pending_plan = SimpleNamespace(
        confirmation_policy="confirm",
        confirmation_token="",
        summary="plan restaurado",
    )
    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        lambda conversation_id: engine,
        emitted.append,
        initial_conversation_id="a",
        lifecycle=catalog,
    )
    mux.handle({"type": "hello", "id": 1})
    assert catalog.runtime["a"] == (protocol.RUNTIME_AWAITING_APPROVAL, None)
    assert engine.calls == []
    mux.handle({"type": "conversation.get", "id": 2, "conversation_id": "a"})
    approval = [event for event in emitted if event["type"] == "approval"][-1]
    assert approval["turn_id"].startswith("recovery:")
    assert approval["conversation_id"] == "a"
    assert engine.calls == []
    mux.handle(
        {
            "type": "approve",
            "id": 3,
            "conversation_id": "a",
            "turn_id": approval["turn_id"],
        }
    )
    mux.wait(1)
    assert engine.calls == ["/approve"]


def test_archived_running_restarts_interrupted_and_long_id_stays_wire_valid(tmp_path: Path) -> None:
    conversation_id = "a" * 128
    catalog = _Catalog(tmp_path, ids=(conversation_id,))
    catalog.archived.add(conversation_id)
    catalog.runtime[conversation_id] = (protocol.RUNTIME_RUNNING, None)
    catalog.active_id = None
    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        lambda selected: (_ for _ in ()).throw(AssertionError(selected)),
        emitted.append,
        initial_conversation_id="desktop-default",
        lifecycle=catalog,
    )
    mux.handle({"type": "hello", "id": 1})
    summary = next(item for item in catalog.list_summaries() if item.conversation_id == conversation_id)
    assert summary.runtime_status == protocol.RUNTIME_INTERRUPTED
    recovery = next(
        event for event in emitted if event["type"] == "runtime.status" and event["conversation_id"] == conversation_id
    )
    assert protocol.validate_operation_id(recovery["operation_id"]) == recovery["operation_id"]


def test_stage_commit_wins_over_late_cancel_and_publishes_ref(tmp_path: Path) -> None:
    returned = threading.Event()
    release = threading.Event()

    class _BlockingRef:
        def to_dict(self):
            returned.set()
            release.wait(2)
            return {
                "attachment_id": "committed-1",
                "conversation_id": "a",
                "display_name": "done.txt",
                "mime_type": "text/plain",
                "size_bytes": 1,
                "sha256": "c" * 64,
                "source": "picker",
                "extraction_status": "pending",
                "created_at": "2026-07-16T12:00:00Z",
            }

    class _CommittedAttachments(_Attachments):
        def stage(self, scope, items, *, operation_id, progress, cancel_event):
            return (_BlockingRef(),)

    mux, emitted, _, _, _ = _mux(tmp_path, attachments=_CommittedAttachments())
    mux.handle(_stage_request("a", "commit-race", [tmp_path / "done.txt"]))
    assert returned.wait(1)
    operation_id = next(
        event["operation_id"] for event in emitted if event["type"] == "ack" and event.get("id") == "commit-race"
    )
    mux.handle(
        {
            "type": "attachment.cancel",
            "id": "commit-race",
            "operation_id": operation_id,
            "conversation_id": "a",
        }
    )
    release.set()
    mux.wait(1)
    staged = next(event for event in emitted if event["type"] == "attachment.staged")
    assert staged["attachments"][0]["attachment_id"] == "committed-1"
    assert not any(event.get("code") == "cancelled" for event in emitted)
    assert len([event for event in emitted if event["type"] == "ack" and event.get("id") == "commit-race"]) == 1
    assert any("completada" in event.get("message", "") for event in emitted if event["type"] == "error")


def test_awaiting_approval_blocks_tools_and_staging(tmp_path: Path) -> None:
    attachments = _Attachments()
    mux, emitted, engines, catalog, _ = _mux(tmp_path, attachments=attachments)
    mux.handle({"type": "conversation.get", "id": 0, "conversation_id": "a"})
    engines["a"].pending_plan = SimpleNamespace(
        confirmation_policy="confirm",
        confirmation_token="",
        summary="pendiente",
    )
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "requiere"})
    mux.wait(1)
    mux.handle({"type": "tool.run", "id": 2, "conversation_id": "a", "name": "noop", "args": {}})
    mux.handle(_stage_request("a", "blocked-stage", [tmp_path / "one.txt"]))
    assert attachments.stage_items == []
    assert len([event for event in emitted if event["type"] == "busy"]) >= 2
    assert catalog.runtime["a"][0] == protocol.RUNTIME_AWAITING_APPROVAL


def test_attachment_operation_ids_are_bounded_and_busy_rejection_is_reusable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(bridge_multiplexer, "_MAX_SEEN_ATTACHMENT_OPERATIONS", 3)
    gate = threading.Event()
    mux, emitted, engines, _, _ = _mux(tmp_path, gates={"a": gate}, attachments=_Attachments())
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "ocupa"})
    assert engines["a"].started.wait(1)
    mux.handle(_stage_request("a", "retry-id", [tmp_path / "busy.txt"]))
    gate.set()
    mux.wait(1)
    mux.handle(_stage_request("a", "retry-id", [tmp_path / "ok.txt"]))
    mux.wait(1)
    staged = next(event for event in emitted if event["type"] == "attachment.staged" and event["id"] == "retry-id")
    assert staged["operation_id"] != "retry-id"
    for index in range(5):
        mux.handle(_stage_request("b", f"bounded-{index}", [tmp_path / f"{index}.txt"]))
        mux.wait(1)
    assert len(mux._seen_attachment_operation_ids) == 3  # noqa: SLF001


def test_attachment_thread_start_failure_leaves_pool_idle(tmp_path: Path, monkeypatch) -> None:
    original_start = threading.Thread.start

    def start(thread):
        if "attachment-stage" in thread.name:
            raise RuntimeError("thread agotado")
        return original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    mux, emitted, _, _, _ = _mux(tmp_path, attachments=_Attachments())
    mux.handle(_stage_request("a", "start-fails", [tmp_path / "one.txt"]))
    assert mux.pool.state_for("a") == protocol.RUNTIME_IDLE
    assert any(event.get("code") == "attachment_stage_failed" for event in emitted)
    mux.close()


def test_model_change_is_busy_while_conversation_turn_runs(tmp_path: Path) -> None:
    gate = threading.Event()
    settings = _ModelSettings()
    mux, emitted, engines, _, _ = _mux(tmp_path, gates={"a": gate}, model_settings=settings)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "largo"})
    assert engines["a"].started.wait(1)
    mux.handle({"type": "model.set", "id": 2, "conversation_id": "a", "model_id": "model-new"})
    assert settings.models == {}
    assert any(event["type"] == "busy" and event.get("id") == 2 for event in emitted)
    gate.set()
    mux.wait(1)


def test_persisted_model_change_emits_truth_when_live_sync_is_deferred(tmp_path: Path) -> None:
    class _FailAfterWrite(_ModelSettings):
        def __init__(self):
            super().__init__()
            self.sync_calls = 0

        def sync_engine(self, engine, scope):
            self.sync_calls += 1
            if self.models and self.sync_calls >= 4:
                raise RuntimeError("apply failed")
            return super().sync_engine(engine, scope)

    settings = _FailAfterWrite()
    mux, emitted, _, _, _ = _mux(tmp_path, model_settings=settings)
    mux.handle({"type": "model.set", "id": 1, "conversation_id": "a", "model_id": "model-new"})
    assert settings.models["a"] == "model-new"
    assert any(event["type"] == "ack" and event.get("id") == 1 for event in emitted)
    assert any(event["type"] == "model.changed" and event["model"]["model_id"] == "model-new" for event in emitted)
    assert any(event.get("code") == "binding_sync_pending" for event in emitted)


def test_delete_stale_timestamp_keeps_idle_session_alive(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a", "b"))
    catalog.active_id = "a"
    mux, emitted, engines, _, factory_calls = _mux(tmp_path, catalog=catalog)
    mux.handle({"type": "conversation.get", "id": 1, "conversation_id": "b"})
    mux.handle(
        {
            "type": "conversation.delete",
            "id": 2,
            "conversation_id": "b",
            "confirmation": "borrar b",
            "expected_updated_at": "u0",
        }
    )
    assert engines["b"].close_calls == 0
    assert factory_calls.count("b") == 1
    assert "b" in mux._sessions  # noqa: SLF001
    assert any("expected_updated_at" in event.get("message", "") for event in emitted if event["type"] == "error")


def test_catalog_awaiting_wins_over_stale_active_bridge_state(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path, ids=("a",))
    catalog.runtime["a"] = (protocol.RUNTIME_AWAITING_APPROVAL, None)
    state = MemoryBridgeStatePort(
        {
            "parallelism": 2,
            "active": [{"conversation_id": "a", "operation_id": "t1"}],
            "queued": [],
            "recovery": [],
        }
    )
    emitted: list[dict] = []
    mux = BridgeMultiplexer(
        lambda conversation_id: (_ for _ in ()).throw(AssertionError(conversation_id)),
        emitted.append,
        initial_conversation_id="a",
        lifecycle=catalog,
        state_port=state,
    )
    mux.handle({"type": "hello", "id": 1})
    assert catalog.runtime["a"] == (protocol.RUNTIME_AWAITING_APPROVAL, None)
    listed = [event for event in emitted if event["type"] == "conversation.catalog"][-1]
    assert listed["conversations"][0]["runtime_status"] == protocol.RUNTIME_AWAITING_APPROVAL
    assert not any(event.get("status") == protocol.RUNTIME_INTERRUPTED for event in emitted)


def test_shutdown_deadline_ignores_blocked_runtime_persistence(tmp_path: Path) -> None:
    class _BlockedCatalog(_Catalog):
        def __init__(self, root):
            super().__init__(root)
            self.entered = threading.Event()
            self.release = threading.Event()

        def set_runtime_status(self, conversation_id, *, runtime_status, queued_position):
            if runtime_status == protocol.RUNTIME_RUNNING:
                self.entered.set()
                self.release.wait(2)
            return super().set_runtime_status(
                conversation_id,
                runtime_status=runtime_status,
                queued_position=queued_position,
            )

    catalog = _BlockedCatalog(tmp_path)
    mux, _, _, _, _ = _mux(tmp_path, catalog=catalog)
    caller = threading.Thread(
        target=lambda: mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "bloquea"})
    )
    caller.start()
    assert catalog.entered.wait(1)
    started = time.monotonic()
    mux.close(timeout=0.03)
    assert time.monotonic() - started < 0.15
    catalog.release.set()
    caller.join(1)
    assert caller.is_alive() is False


def test_shutdown_deadline_ignores_blocked_bridge_state_port(tmp_path: Path) -> None:
    class _BlockedState:
        def __init__(self):
            self.calls = 0
            self.entered = threading.Event()
            self.release = threading.Event()

        def load(self):
            return {}

        def save(self, state):
            self.calls += 1
            if self.calls >= 2:
                self.entered.set()
                self.release.wait(2)

    state = _BlockedState()
    mux, _, _, _, _ = _mux(tmp_path, state=state)
    caller = threading.Thread(
        target=lambda: mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "bloquea"})
    )
    caller.start()
    assert state.entered.wait(1)
    started = time.monotonic()
    mux.close(timeout=0.03)
    assert time.monotonic() - started < 0.15
    state.release.set()
    caller.join(1)
    assert caller.is_alive() is False


def test_shutdown_timeout_is_one_global_budget_for_multiple_sessions(tmp_path: Path) -> None:
    gates = {conversation_id: threading.Event() for conversation_id in ("a", "b")}
    mux, _, engines, _, _ = _mux(tmp_path, gates=gates)
    mux.handle({"type": "chat", "id": 1, "conversation_id": "a", "text": "A"})
    mux.handle({"type": "chat", "id": 2, "conversation_id": "b", "text": "B"})
    assert engines["a"].started.wait(1) and engines["b"].started.wait(1)
    started = time.monotonic()
    mux.close(timeout=0.04)
    assert time.monotonic() - started < 0.15
    gates["a"].set()
    gates["b"].set()
    deadline = time.monotonic() + 1
    while any(engine.close_calls == 0 for engine in engines.values()) and time.monotonic() < deadline:
        threading.Event().wait(0.01)
    assert all(engine.close_calls == 1 for engine in engines.values())


def test_two_conversations_same_workspace_share_lock_authority(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    authority = SharedWorkspaceLockAuthority(tmp_path / "data")
    engines = []
    for conversation_id in ("a", "b"):
        scope = replace(
            ConversationScope(conversation_id, tmp_path / conversation_id),
            primary_working_directory=workspace,
        )
        engine = SimpleNamespace(
            conversation_scope=scope,
            agent_runtime=SimpleNamespace(
                workspace_locks=None, conflict_resolution=None, scheduler=None, executor=None
            ),
            patcher=SimpleNamespace(workspace_locks=None),
            tool_registry=SimpleNamespace(patcher=SimpleNamespace(workspace_locks=None)),
        )
        authority.bind(engine)
        engines.append(engine)
    first, second = engines
    assert first.agent_runtime.workspace_locks is second.agent_runtime.workspace_locks
    assert first.patcher.workspace_locks is first.agent_runtime.workspace_locks
    assert second.tool_registry.patcher.workspace_locks is first.agent_runtime.workspace_locks
