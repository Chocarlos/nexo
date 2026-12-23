"""Comportamiento de BridgeSession: mapeo callback->evento, serializacion,
aprobaciones confirm_strict, recuperacion de errores y cancelacion.

Usa un engine FALSO (sin Ollama/modelo) que reproduce el contrato de
``engine.process(text, progress_callback, stream_callback) -> str``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from nexo.bridge import protocol, turn_stages
from nexo.bridge import session as bridge_session
from nexo.bridge.runtime_pool import ConversationRuntimePool, PoolOperation
from nexo.bridge.session import BridgeSession, _turn_outcome
from nexo.cancellation import raise_if_cancelled
from nexo.contracts import TaskRuntimeState
from nexo.conversation_scope import ConversationScope, ConversationScopeStore, PermissionMode
from nexo.event_bus import AgentEvent, EventBus
from nexo.memory import ConversationMemory
from nexo.patcher import PendingPatch, ProposedFileChange
from nexo.response_cycle import ResponseCycleResult
from nexo.tools import ToolResult
from nexo.validator import ValidationResult


@dataclass
class _Progress:
    stage: str
    message: str = ""
    iteration: int = 0


@dataclass
class _Pending:
    confirmation_policy: str = ""
    confirmation_token: str = ""
    summary: str = ""


class FakeEngine:
    conversation_scope: ConversationScope
    conversation_scope_store: ConversationScopeStore
    session: SimpleNamespace
    event_bus: EventBus
    tool_registry: object

    def __init__(
        self,
        *,
        progress=(),
        tokens=(),
        response="ok",
        raises=None,
        pending_patch=None,
        pending_action=None,
        pending_plan=None,
        patcher=None,
        agent_runtime=None,
        gate: threading.Event | None = None,
    ) -> None:
        self._progress = list(progress)
        self._tokens = list(tokens)
        self._response = response
        self._raises = raises
        self.pending_patch = pending_patch
        self.pending_action = pending_action
        self.pending_plan = pending_plan
        self.patcher = patcher
        self.agent_runtime = agent_runtime
        self._gate = gate
        self.calls: list[str] = []
        self.attachment_calls: list[tuple[str, ...]] = []
        self._inflight = 0
        self.max_inflight = 0
        self._lock = threading.Lock()

    def close(self) -> None:
        pass

    def process(self, user_input, progress_callback=None, stream_callback=None, attachment_ids=()):
        with self._lock:
            self._inflight += 1
            self.max_inflight = max(self.max_inflight, self._inflight)
        try:
            self.calls.append(user_input)
            self.attachment_calls.append(tuple(attachment_ids))
            if self._gate is not None:
                self._gate.wait(5)
            if self._raises is not None:
                raise self._raises
            for update in self._progress:
                if progress_callback is not None:
                    progress_callback(update)
            for chunk in self._tokens:
                if stream_callback is not None:
                    stream_callback(chunk)
            return self._response
        finally:
            with self._lock:
                self._inflight -= 1


class Collector:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, event: dict) -> None:
        with self._lock:
            self.events.append(event)

    def types(self) -> list[str]:
        return [event["type"] for event in self.events]

    def of(self, event_type: str) -> list[dict]:
        return [event for event in self.events if event["type"] == event_type]


def _drive(session: BridgeSession, request: dict) -> None:
    session.handle(request)
    session.wait()


class _RecoveryRuntime:
    def __init__(self, job_id: str) -> None:
        self.active_job_id = job_id
        self.job_id = job_id
        self.calls = 0

    def get_job(self, job_id: str):
        assert job_id == self.job_id
        return SimpleNamespace(job_id=job_id, status="running")

    def run_next(self):
        self.calls += 1
        return SimpleNamespace(job_id=self.job_id, status="completed")


def test_hello_marks_interrupted_job_without_reexecution_and_preserves_permission(tmp_path):
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("recover")
    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    scope = replace(scope, interrupted_job_id="job-recover")
    store.save(scope)
    runtime = _RecoveryRuntime("job-recover")
    engine = FakeEngine(agent_runtime=runtime)
    engine.conversation_scope = scope
    engine.conversation_scope_store = store
    col = Collector()
    session = BridgeSession(engine, col)

    _drive(session, {"type": "hello", "id": 1})

    restored = store.load("recover")
    assert runtime.calls == 0
    assert restored.interrupted_job_id == "job-recover"
    assert restored.permission_mode is PermissionMode.AUTOMATIC
    recovery = [event for event in col.of(protocol.EVT_ACTIVITY) if event["kind"] == "recovery"]
    assert [event["payload"]["status"] for event in recovery] == [protocol.RUNTIME_INTERRUPTED]
    assert col.of(protocol.EVT_RUNTIME_STATUS)[0]["recovery"] is True


def test_conversation_get_restores_persisted_history_to_desktop(tmp_path):
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("history")
    memory = ConversationMemory(max_messages=20, summary_max_chars=1000)
    memory.load(
        messages=[
            {"role": "user", "content": "continua el trabajo"},
            {"role": "assistant", "content": "checkpoint restaurado"},
        ],
        summary="",
    )
    engine = FakeEngine()
    engine.conversation_scope = scope
    engine.conversation_scope_store = store
    engine.session = SimpleNamespace(memory=memory)
    col = Collector()

    _drive(BridgeSession(engine, col), {"type": "conversation.get", "id": 1})

    assert col.types() == [
        protocol.EVT_ACK,
        protocol.EVT_CONVERSATION_SCOPE,
        protocol.EVT_CONVERSATION_HISTORY,
    ]
    assert col.of(protocol.EVT_CONVERSATION_HISTORY)[0]["messages"] == [
        {"role": "user", "content": "continua el trabajo"},
        {"role": "assistant", "content": "checkpoint restaurado"},
    ]


def test_sensitive_read_event_exposes_exact_path_only_to_live_desktop_activity(tmp_path):
    event_bus = EventBus()
    engine = FakeEngine()
    engine.event_bus = event_bus
    col = Collector()
    session = BridgeSession(engine, col)
    exact_path = str((tmp_path / ".env").resolve())

    event_bus.emit(
        AgentEvent(
            event_type="sensitive_file_read",
            source="test",
            payload={"category": "environment_secrets", "result": "ok", "path_redacted": "**/.env"},
            ephemeral_payload={"path": exact_path},
        )
    )

    activity = col.of(protocol.EVT_ACTIVITY)[-1]
    assert activity["kind"] == "sensitive_file_read"
    assert activity["payload"]["path"] == exact_path
    assert session.handle({"type": "shutdown", "id": 99}) is False
    event_bus.emit(
        AgentEvent(
            event_type="sensitive_file_read",
            source="test",
            payload={"category": "other", "result": "ok"},
            ephemeral_payload={"path": "ignored"},
        )
    )
    assert len(col.of(protocol.EVT_ACTIVITY)) == 1


@pytest.mark.parametrize("initial_stage", ["plan", "compact"])
def test_chat_streams_tokens_and_final_message(initial_stage):
    engine = FakeEngine(
        progress=[_Progress(initial_stage, "preparando"), _Progress("model", "generando")],
        tokens=["Ho", "la"],
        response="Hola!",
    )
    col = Collector()
    _drive(BridgeSession(engine, col), {"type": "chat", "id": 1, "text": "hola"})

    assert col.types() == [
        protocol.EVT_ACK,
        protocol.EVT_RUNTIME_STATUS,  # running
        protocol.EVT_TURN_START,
        protocol.EVT_PHASE,  # plan
        protocol.EVT_DRAFT_RESET,  # 'model' arranca nueva generacion
        protocol.EVT_PHASE,  # model
        protocol.EVT_TOKEN,  # Ho
        protocol.EVT_TOKEN,  # la
        protocol.EVT_MESSAGE,
        "turn.routing",
        protocol.EVT_RUNTIME_STATUS,  # idle: la operacion se libera ANTES de
        # turn.end para que un chat inmediato al turn.end no reciba busy.
        protocol.EVT_TURN_OUTCOME,
        protocol.EVT_TURN_END,
        protocol.EVT_TURN_DETAILS,
    ]
    tokens = col.of(protocol.EVT_TOKEN)
    assert [token["text"] for token in tokens] == ["Ho", "la"]
    # tokens tras el stage 'model' quedan en la generacion 1 del borrador.
    assert all(token["draft_seq"] == 1 for token in tokens)
    assert col.of(protocol.EVT_MESSAGE)[0]["text"] == "Hola!"
    assert col.of(protocol.EVT_TURN_END)[0]["status"] == protocol.TURN_OK
    assert col.of(protocol.EVT_TURN_OUTCOME)[0]["outcome"] == "ok"
    assert col.of(protocol.EVT_PHASE)[0]["stage"] == initial_stage


def test_bridge_prefers_product_outcome_for_successful_transport():
    engine = SimpleNamespace(
        last_task_state=SimpleNamespace(
            status="blocked",
            current_step="model_call",
            dynamic_context=("El proveedor de modelo fallo durante el ciclo de respuesta.",),
        )
    )
    outcome = _turn_outcome(engine, protocol.TURN_OK)
    assert outcome.outcome == "provider_unavailable"
    assert outcome.recovery_actions == ("retry", "configure_provider")


def test_sequential_chats_get_distinct_turn_ids_and_complete():
    # Sincrono: handle() bloquea hasta terminar el turno; los turnos se serializan
    # de forma natural, cada uno con su turn_id, y ambos corren en orden.
    engine = FakeEngine(response="ok")
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "uno"})
    _drive(session, {"type": "chat", "id": 2, "text": "dos"})
    ends = col.of(protocol.EVT_TURN_END)
    assert len(ends) == 2
    assert {e["turn_id"] for e in ends} == {"t1", "t2"}
    assert engine.calls == ["uno", "dos"]  # ambos corrieron, en orden
    assert engine.max_inflight == 1  # nunca concurrentes


def test_confirm_strict_approval_surfaced_without_autofill():
    patch = _Pending(confirmation_policy="confirm_strict", confirmation_token="git push", summary="Aplicar patch")
    engine = FakeEngine(response="Requiere aprobacion", pending_patch=patch)
    col = Collector()
    _drive(BridgeSession(engine, col), {"type": "chat", "id": 1, "text": "aplica"})

    approvals = col.of(protocol.EVT_APPROVAL)
    assert len(approvals) == 1
    approval = approvals[0]
    assert approval["kind"] == "patch"
    assert approval["confirm_strict"] is True
    assert approval["confirmation_token"] == "git push"  # hint de display; el humano lo reteclea
    assert col.of(protocol.EVT_TURN_END)[0]["status"] == protocol.TURN_AWAITING_APPROVAL


def test_patch_approval_includes_files_and_redacted_diff_preview():
    class _Patcher:
        def preview(self, pending_patch, *, max_chars):
            assert pending_patch.paths == ("app.py",)
            assert max_chars == 20_000
            return "--- a/app.py\n+++ b/app.py\n@@\n-api_key=sk-12345678901234567890\n+api_key=public"

    patch = PendingPatch(
        changes=(ProposedFileChange(path="app.py", content="print('ok')\n"),),
        confirmation_policy="confirm_strict",
        confirmation_token="app.py",
    )
    engine = FakeEngine(response="Requiere aprobacion", pending_patch=patch, patcher=_Patcher())
    col = Collector()
    _drive(BridgeSession(engine, col), {"type": "chat", "id": 1, "text": "aplica"})

    approval = col.of(protocol.EVT_APPROVAL)[0]
    assert approval["files"] == ["app.py"]
    assert "+++ b/app.py" in approval["diff"]
    assert "api_key=[REDACTED]" in approval["diff"]
    assert "sk-12345678901234567890" not in approval["diff"]


def test_patch_approval_redacts_sensitive_file_paths():
    secret_path = "secrets/token=sk-12345678901234567890.py"
    patch = PendingPatch(
        changes=(ProposedFileChange(path=secret_path, content="print('ok')\n"),),
        confirmation_policy="confirm",
    )
    engine = FakeEngine(response="Requiere aprobacion", pending_patch=patch)
    col = Collector()
    _drive(BridgeSession(engine, col), {"type": "chat", "id": 1, "text": "aplica"})

    approval = col.of(protocol.EVT_APPROVAL)[0]
    assert approval["files"] == ["secrets/token=[REDACTED]"]
    assert "sk-12345678901234567890" not in repr(approval)


def test_runtime_patch_approval_uses_job_artifact_diff_and_job_id():
    @dataclass
    class _Job:
        job_id: str = "job-1"
        objective: str = "Aplicar cambio"
        status: str = "awaiting_approval"
        requires_approval: bool = True
        affected_paths: tuple[str, ...] = ("runtime.py",)
        pending_patch: dict | None = None
        artifacts: dict | None = None
        plan: dict | None = None

    class _Runtime:
        active_job_id = "job-1"

        def __init__(self, job):
            self._job = job

        def pending_approvals(self):
            return (self._job,)

    job = _Job(
        pending_patch={
            "changes": [{"path": "runtime.py", "content": "new\n", "operation": "replace"}],
            "confirmation_policy": "confirm_strict",
            "confirmation_token": "runtime.py",
        },
        artifacts={"diff": "--- a/runtime.py\n+++ b/runtime.py\n@@\n-token=supersecret\n+token=public"},
    )
    engine = FakeEngine(response="Job requiere aprobacion", agent_runtime=_Runtime(job))
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "continua"})

    approval = col.of(protocol.EVT_APPROVAL)[0]
    assert approval["job_id"] == "job-1"
    assert approval["kind"] == "patch"
    assert approval["files"] == ["runtime.py"]
    assert "token=[REDACTED]" in approval["diff"]
    assert "supersecret" not in approval["diff"]
    session.handle(
        {
            "type": "approve",
            "id": 2,
            "turn_id": approval["turn_id"],
            "job_id": "job-1",
            "token": "runtime.py",
        }
    )
    assert engine.calls == ["continua"]
    assert col.of(protocol.EVT_ERROR)[-1]["code"] == "runtime_approval_unavailable"


def test_cloud_and_provider_egress_approvals_are_typed_allowlisted_and_path_free(tmp_path):
    @dataclass
    class _Job:
        job_id: str
        objective: str
        status: str = "awaiting_approval"
        requires_approval: bool = True
        affected_paths: tuple[str, ...] = ()
        pending_patch: dict | None = None
        artifacts: dict | None = None
        plan: dict | None = None

    class _Runtime:
        def __init__(self, job):
            self.active_job_id = job.job_id
            self.job = job

        def pending_approvals(self):
            return (self.job,)

    class _ApprovalPort:
        def __init__(self):
            self.calls = []

        def resolve(self, engine, scope, **kwargs):
            self.calls.append(dict(kwargs))
            engine.agent_runtime.job.artifacts = {}
            engine.agent_runtime.job.requires_approval = False
            return "approval resuelta"

    for artifact_key, expected_kind in (
        ("cloud_fallback_approval", "cloud_fallback"),
        ("provider_egress_approval", "provider_egress"),
    ):
        collection = "attachments" if expected_kind == "cloud_fallback" else "manifests"
        approval_artifact = {
            "provider": "openai_compatible",
            "model": "model-a",
            "conversation_id": "conv-a",
            "attempt_id": f"attempt-{expected_kind}",
            "destination": "https://api.example.test/v1",
            "retention": "request_only",
            "delivery": "multipart",
            "path": r"C:\private\never.txt",
            "file_url": "file:///private/never.txt",
            "secret": "sk-12345678901234567890",
            collection: [
                {
                    "request_id": "stage-1",
                    "attachment_id": "att-1",
                    "provider": "openai_compatible",
                    "model": "model-a",
                    "display_name": "one.txt",
                    "size_bytes": 10,
                    "media_type": "text/plain",
                    "destination": "https://api.example.test/v1",
                    "retention": "request_only",
                    "delivery": "multipart",
                    "sha256": "a" * 64,
                    "path": r"C:\private\one.txt",
                },
                {
                    "attachment_id": "att-2",
                    "provider": "openai_compatible",
                    "model": "model-a",
                    "display_name": "two.png",
                    "size_bytes": 20,
                    "media_type": "image/png",
                    "destination": "https://api.example.test/v1",
                    "retention": "request_only",
                    "delivery": "multipart",
                    "sha256": "b" * 64,
                    "file_url": "file:///private/two.png",
                },
            ],
        }
        job = _Job(
            job_id=f"job-{expected_kind}",
            objective=r"Enviar C:\private\secret.txt con sk-12345678901234567890",
            artifacts={artifact_key: approval_artifact},
        )
        col = Collector()
        engine = FakeEngine(response="requiere aprobacion", agent_runtime=_Runtime(job))
        engine.conversation_scope = ConversationScope("conv-a", tmp_path / expected_kind)
        approval_port = _ApprovalPort()
        session = BridgeSession(
            engine,
            col,
            conversation_id="conv-a",
            runtime_approvals=approval_port,
        )
        _drive(
            session,
            {
                "type": "chat",
                "id": 1,
                "conversation_id": "conv-a",
                "text": "continua",
                "attachment_ids": ["att-1", "att-2"],
            },
        )
        event = col.of(protocol.EVT_APPROVAL)[0]
        assert event["kind"] == expected_kind
        assert event["conversation_id"] == "conv-a"
        assert event["turn_id"] == "t1"
        assert event["job_id"] == job.job_id
        assert len(event["egress"][collection]) == 2
        other_collection = "manifests" if collection == "attachments" else "attachments"
        assert other_collection not in event["egress"]
        assert event["egress"][collection][0]["display_name"] == "one.txt"
        rendered = repr(event)
        assert "file_url" not in rendered
        assert "path" not in rendered.casefold()
        assert r"C:\private" not in rendered
        assert "sk-12345678901234567890" not in rendered
        calls_before = list(engine.calls)
        session.handle(
            {
                "type": "reject",
                "id": 2,
                "conversation_id": "conv-a",
                "turn_id": "t1",
            }
        )
        assert engine.calls == calls_before
        assert "job_id" in col.of(protocol.EVT_ERROR)[-1]["message"]
        response_type = "approve" if expected_kind == "cloud_fallback" else "reject"
        _drive(
            session,
            {
                "type": response_type,
                "id": 3,
                "conversation_id": "conv-a",
                "turn_id": "t1",
                "job_id": job.job_id,
            },
        )
        assert engine.calls == ["continua"]
        assert engine.attachment_calls == [("att-1", "att-2")]
        assert approval_port.calls[-1]["decision"] == response_type
        assert approval_port.calls[-1]["job_id"] == job.job_id
        assert approval_port.calls[-1]["expected_fingerprint"]


def test_non_strict_plan_approval_has_no_token():
    engine = FakeEngine(response="Plan listo", pending_plan=_Pending(summary="Mi plan"))
    col = Collector()
    _drive(BridgeSession(engine, col), {"type": "chat", "id": 1, "text": "planea"})
    approval = col.of(protocol.EVT_APPROVAL)[0]
    assert approval["kind"] == "plan"
    assert approval["confirm_strict"] is False
    assert "confirmation_token" not in approval


def test_egress_preview_fails_closed_for_malformed_or_hidden_batch_items():
    item = {
        "attachment_id": "att-1",
        "provider": "provider-a",
        "model": "model-a",
        "display_name": "one.txt",
        "size_bytes": 1,
        "media_type": "text/plain",
        "destination": "https://api.example.test/v1",
        "retention": "request_only",
        "delivery": "multipart",
        "sha256": "a" * 64,
    }
    base = {
        "conversation_id": "conv-a",
        "provider": "provider-a",
        "model": "model-a",
        "attempt_id": "attempt-a",
        "destination": "https://api.example.test/v1",
        "retention": "request_only",
        "delivery": "multipart",
    }
    with pytest.raises(ValueError, match="sha256"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "manifests": [item, {**item, "attachment_id": "att-2", "sha256": "bad"}]}
        )
    with pytest.raises(ValueError, match="1..64"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {
                **base,
                "manifests": [
                    {**item, "attachment_id": f"att-{index}", "sha256": f"{index:064x}"} for index in range(65)
                ],
            }
        )
    with pytest.raises(ValueError, match="provider"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "provider": r"provider C:\private\secret.txt", "manifests": [item]}
        )
    with pytest.raises(ValueError, match="attempt_id"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "attempt_id": "bad\nrequest", "manifests": [item]}
        )
    with pytest.raises(ValueError, match="request_id"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "manifests": [{**item, "request_id": "x" * 129}]}
        )
    with pytest.raises(ValueError, match="solo manifests"):
        bridge_session._safe_egress_preview(base)  # noqa: SLF001
    with pytest.raises(ValueError, match="solo manifests"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "attachments": [item], "manifests": [item]}
        )
    with pytest.raises(ValueError, match="1..64"):
        bridge_session._safe_egress_preview({**base, "manifests": []})  # noqa: SLF001


@pytest.mark.parametrize(
    ("field", "unsafe"),
    [
        ("provider", "Bearer abcdefghijklmnop"),
        ("model", "model\u202esecret"),
        ("destination", "https://user:pass@example.test/upload"),
        ("destination", "https://example.test/upload?token=value"),
        ("retention", "api_key=abcdefghijk"),
        ("delivery", "secret=abcdefghijk"),
    ],
)
def test_egress_preview_rejects_secret_or_unsafe_semantic_fields(field, unsafe):
    item = {
        "attachment_id": "att-1",
        "provider": "provider-a",
        "model": "model-a",
        "display_name": "one.txt",
        "size_bytes": 1,
        "media_type": "text/plain",
        "destination": "https://api.example.test/v1",
        "retention": "request_only",
        "delivery": "multipart",
        "sha256": "a" * 64,
    }
    base = {
        "conversation_id": "conv-a",
        "provider": "provider-a",
        "model": "model-a",
        "attempt_id": "attempt-a",
        "destination": "https://api.example.test/v1",
        "retention": "request_only",
        "delivery": "multipart",
        "manifests": [item],
    }
    with pytest.raises(ValueError, match=field):
        bridge_session._safe_egress_preview({**base, field: unsafe})  # noqa: SLF001


@pytest.mark.parametrize(
    ("field", "unsafe"),
    [
        ("display_name", "secret=abcdefghijk"),
        ("media_type", "text/plain\u2066"),
        ("destination", "https://user:pass@example.test/upload"),
        ("retention", "token=abcdefghijk"),
        ("delivery", "Bearer abcdefghijklmnop"),
    ],
)
def test_egress_preview_rejects_secret_in_every_item_text_field(field, unsafe):
    item = {
        "attachment_id": "att-1",
        "provider": "provider-a",
        "model": "model-a",
        "display_name": "one.txt",
        "size_bytes": 1,
        "media_type": "text/plain",
        "destination": "https://api.example.test/v1",
        "retention": "request_only",
        "delivery": "multipart",
        "sha256": "a" * 64,
    }
    base = {
        "conversation_id": "conv-a",
        "provider": "provider-a",
        "model": "model-a",
        "attempt_id": "attempt-a",
        "destination": "https://api.example.test/v1",
        "retention": "request_only",
        "delivery": "multipart",
        "manifests": [{**item, field: unsafe}],
    }
    with pytest.raises(ValueError, match=field):
        bridge_session._safe_egress_preview(base)  # noqa: SLF001


@pytest.mark.parametrize(
    "destination",
    [
        "https://api.anthropic.com",
        "https://api.openai.com/v1",
        "https://provider.example.com/api/files",
        "http://localhost:11434/api/chat",
        "http://127.0.0.1:8080/v1/files",
        "http://[::1]:8080/v1",
    ],
)
def test_egress_destination_accepts_only_provider_endpoints(destination):
    assert bridge_session._safe_egress_destination(destination) == destination  # noqa: SLF001


@pytest.mark.parametrize(
    "destination",
    [
        "https://host/home/usuario/.ssh",
        "https://api.example.com/home/usuario/.ssh",
        "https://api.example.com/C:secret",
        "C:secret",
        "/home/usuario/.ssh",
        "https://api.example.com/api/../secret",
        "https://api.example.com/api//files",
        "https://api.example.com/api/%2e%2e/secret",
        "https://api.example.com/v1/.ssh",
        "https://user:pass@api.example.com/v1",
        "https://api.example.com/v1?token=value",
        "https://api.example.com/v1?",
        "https://api.example.com/v1#secret",
        "https://api.example.com/v1#",
        "http://api.anthropic.com/v1",
        "http://192.168.1.10/v1",
        "https://0177.0.0.1/v1",
        "https://-bad.example/v1",
    ],
)
def test_egress_destination_rejects_local_or_ambiguous_paths(destination):
    assert bridge_session._safe_egress_destination(destination) == ""  # noqa: SLF001


def test_egress_preview_applies_destination_policy_to_top_level_and_items() -> None:
    safe_destination = "https://api.openai.com/v1/files"
    item = {
        "attachment_id": "att-1",
        "display_name": "one.txt",
        "size_bytes": 1,
        "media_type": "text/plain",
        "destination": safe_destination,
        "retention": "request",
        "delivery": "files",
        "sha256": "a" * 64,
    }
    base = {
        "conversation_id": "conv-a",
        "provider": "openai",
        "model": "gpt-5",
        "attempt_id": "attempt-a",
        "destination": safe_destination,
        "retention": "request",
        "delivery": "files",
        "manifests": [item],
    }
    with pytest.raises(ValueError, match="Egress destination invalido"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "destination": "https://host/home/usuario/.ssh"}
        )
    with pytest.raises(ValueError, match="Item egress destination invalido"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**base, "manifests": [{**item, "destination": "https://api.example.com/api/../secret"}]}
        )


def test_f4_manifest_shape_roundtrip_derives_canonical_wire_digest() -> None:
    digest_a = "a" * 64
    digest_b = "b" * 64

    def manifest(
        attachment_id,
        digest,
        *,
        sha256: str | None = "[REDACTED_TOKEN]",
        model="claude-sonnet-4-5",
        destination="https://api.anthropic.com",
    ):
        payload = {
            "request_id": f"request-{attachment_id}",
            "attachment_id": attachment_id,
            "display_name": f"{attachment_id}.txt",
            "size_bytes": 4,
            "media_type": "text/plain",
            "provider": "anthropic",
            "model": model,
            "destination": destination,
            "retention": "request",
            "delivery": "files",
            "content_digest": digest,
            "extra_alias": "no-wire",
        }
        if sha256 is not None:
            payload["sha256"] = sha256
        return payload

    artifact = {
        "provider": "anthropic",
        "model": "claude-sonnet-4-5",
        "conversation_id": "conv-a",
        "attempt_id": "attempt-anthropic-1",
        "manifests": [
            manifest("att-1", digest_a),
            manifest("att-2", digest_b, sha256=digest_b),
        ],
    }
    persisted_equivalent = json.loads(json.dumps(artifact))
    payload = bridge_session._approval_payload_from_egress(  # noqa: SLF001
        persisted_equivalent,
        kind="provider_egress",
        job_id="job-1",
        conversation_id="conv-a",
        summary_fallback="",
    )
    assert payload is not None
    preview = payload["egress"]
    assert preview["provider"] == "anthropic"
    assert preview["model"] == "claude-sonnet-4-5"
    assert preview["destination"] == "https://api.anthropic.com"
    assert preview["retention"] == "request"
    assert preview["delivery"] == "files"
    assert [item["sha256"] for item in preview["manifests"]] == [digest_a, digest_b]
    assert set(preview["manifests"][0]) == {
        "request_id",
        "attachment_id",
        "display_name",
        "size_bytes",
        "media_type",
        "destination",
        "retention",
        "delivery",
        "sha256",
    }
    assert "content_digest" not in repr(preview)
    assert "REDACTED" not in repr(preview)
    assert "extra_alias" not in repr(preview)

    with pytest.raises(ValueError, match="duplicado"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**artifact, "manifests": [manifest("att-1", digest_a), manifest("att-1", digest_a)]}
        )

    namespaced = bridge_session._safe_egress_preview(  # noqa: SLF001
        {
            **artifact,
            "model": "org/claude+beta:v1",
            "manifests": [manifest("att-1", digest_a, model="org/claude+beta:v1")],
        }
    )
    assert namespaced["model"] == "org/claude+beta:v1"
    for field, value in (
        ("provider", "https://provider.example"),
        ("model", "https://model.example/v1"),
        ("retention", "request/forever"),
        ("delivery", "files inline"),
    ):
        with pytest.raises(ValueError, match=field):
            bridge_session._safe_egress_preview({**artifact, field: value})  # noqa: SLF001

    provider_attachment = {
        **artifact,
        "manifests": None,
        "attachments": [
            {
                "attachment_id": "att-inherited",
                "display_name": "inherited.txt",
                "size_bytes": 2,
                "media_type": "text/plain",
                "destination": "https://api.anthropic.com",
                "retention": "request",
                "delivery": "inline",
                "content_digest": "f" * 64,
            }
        ],
    }
    provider_attachment.pop("manifests")
    with pytest.raises(ValueError, match="solo manifests"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            provider_attachment,
            kind="provider_egress",
        )

    content_only = {**artifact, "manifests": [manifest("att-1", digest_a, sha256=None)]}
    assert bridge_session._safe_egress_preview(content_only)["manifests"][0]["sha256"] == digest_a  # noqa: SLF001
    both_match = {**artifact, "manifests": [manifest("att-1", digest_a, sha256=digest_a)]}
    assert bridge_session._safe_egress_preview(both_match)["manifests"][0]["sha256"] == digest_a  # noqa: SLF001

    with pytest.raises(ValueError, match="no coincide"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**artifact, "model": "claude-opus-4-1"}
        )
    with pytest.raises(ValueError, match="destination no coincide"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**artifact, "destination": "https://api.anthropic.com/v2"}
        )
    with pytest.raises(ValueError, match="sin model"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {key: value for key, value in artifact.items() if key != "model"}
        )
    with pytest.raises(ValueError, match="heterogeneo"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {
                **artifact,
                "manifests": [
                    manifest("att-1", digest_a),
                    manifest("att-2", digest_b, destination="https://api.anthropic.com/v2"),
                ],
            }
        )
    with pytest.raises(ValueError, match="digest no coincide"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**artifact, "manifests": [manifest("att-1", digest_a, sha256=digest_b)]}
        )
    with pytest.raises(ValueError, match="sha256 invalido"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**artifact, "manifests": [manifest("att-1", digest_a, sha256="[REDACTED]")]}
        )
    with pytest.raises(ValueError, match="otra conversacion"):
        bridge_session._approval_payload_from_egress(  # noqa: SLF001
            {**artifact, "conversation_id": "conv-b"},
            kind="provider_egress",
            job_id="job-1",
            conversation_id="conv-a",
            summary_fallback="",
        )


def test_real_cloud_fallback_request_supports_text_only_and_inherited_attachment_fields() -> None:
    documented_f4_shape = {
        "attempt_id": "attempt-cloud-1",
        "provider": "anthropic",
        "model": "claude-sonnet-4-5",
        "conversation_id": "conv-a",
        "destination": "https://api.anthropic.com",
        "retention": "request",
        "delivery": "inline",
        "attachments": [],
    }
    text_only = bridge_session._safe_egress_preview(  # noqa: SLF001
        documented_f4_shape,
        kind="cloud_fallback",
    )
    assert text_only["attachments"] == []
    assert set(text_only) == {
        "provider",
        "model",
        "attempt_id",
        "destination",
        "retention",
        "delivery",
        "attachments",
    }

    digest = "e" * 64
    attachment_shape: dict[str, Any] = {
        **documented_f4_shape,
        "delivery": "files",
        "attachments": [
            {
                "request_id": "stage-cloud-1",
                "attachment_id": "att-cloud-1",
                "conversation_id": "conv-a",
                "display_name": "context.txt",
                "size_bytes": 7,
                "media_type": "text/plain",
                "content_digest": digest,
                "sha256": "[REDACTED_TOKEN]",
            }
        ],
    }
    with_attachment = bridge_session._safe_egress_preview(  # noqa: SLF001
        attachment_shape,
        kind="cloud_fallback",
    )
    item = with_attachment["attachments"][0]
    assert item["sha256"] == digest
    assert item["destination"] == "https://api.anthropic.com"
    assert item["retention"] == "request"
    assert item["delivery"] == "files"
    assert "provider" not in item and "model" not in item and "conversation_id" not in item

    with pytest.raises(ValueError, match="solo attachments"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {**documented_f4_shape, "manifests": []},
            kind="cloud_fallback",
        )
    with pytest.raises(ValueError, match="sin destination"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {key: value for key, value in documented_f4_shape.items() if key != "destination"},
            kind="cloud_fallback",
        )
    with pytest.raises(ValueError, match="otra conversacion"):
        bridge_session._safe_egress_preview(  # noqa: SLF001
            {
                **attachment_shape,
                "attachments": [{**attachment_shape["attachments"][0], "conversation_id": "conv-b"}],
            },
            kind="cloud_fallback",
        )


def test_approve_sends_typed_token_verbatim_for_session_pending():
    # Aprobacion a nivel SESSION (lo que surfacea el bridge): el token CRUDO es lo
    # que hace strict_match en el command handler y aplica el patch/action. Un
    # "/approve <token>" misrutearia a _approve_job y NO aplicaria (regresion del
    # hallazgo de re-auditoria).
    engine = FakeEngine(
        response="Aprobado",
        pending_patch=_Pending(
            confirmation_policy="confirm_strict",
            confirmation_token="git push",
        ),
    )
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "aplica"})
    owner_turn = col.of(protocol.EVT_APPROVAL)[-1]["turn_id"]
    _drive(session, {"type": "approve", "id": 2, "turn_id": owner_turn, "token": "git push"})
    assert engine.calls == ["aplica", "git push"]


def test_approve_without_token_sends_bare_approve():
    # No estricto (p.ej. plan): "/approve" a secas.
    engine = FakeEngine(response="ok", pending_plan=_Pending(summary="plan"))
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "planea"})
    owner_turn = col.of(protocol.EVT_APPROVAL)[-1]["turn_id"]
    _drive(session, {"type": "approve", "id": 2, "turn_id": owner_turn})
    assert engine.calls == ["planea", "/approve"]


def test_approve_with_job_id_uses_job_command():
    # Jobs del runtime (aun no surfaceado): "/approve <job_id> [token]".
    assert BridgeSession._approve_command({"job_id": "job-1", "token": "git push"}) == "/approve job-1 git push"


def test_reject_routes_to_deny():
    engine = FakeEngine(response="Rechazado", pending_plan=_Pending(summary="plan"))
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "planea"})
    owner_turn = col.of(protocol.EVT_APPROVAL)[-1]["turn_id"]
    _drive(session, {"type": "reject", "id": 3, "turn_id": owner_turn})
    assert engine.calls == ["planea", "/deny"]


def test_reject_model_patch_clears_session_and_durable_job_without_republishing(mock_engine):
    pending_patch = PendingPatch(
        changes=(ProposedFileChange(path="example.py", content="print('corregido')\n", language="python"),)
    )
    cycle_result = ResponseCycleResult(
        response="Patch listo para revision.",
        prompt_tokens=0,
        nodes=("router", "review"),
        validation=ValidationResult(status="PASS"),
        pending_patch=pending_patch,
        pipeline_run=None,
        last_task_state=TaskRuntimeState(status="running", current_step="review", loop_iteration=0),
        last_model_alias_used="local_default",
        model_notice="",
    )
    collector = Collector()
    session = BridgeSession(mock_engine, collector)

    with (
        patch.object(mock_engine, "_run_agentic_prepass", return_value=None),
        patch.object(mock_engine.response_cycle, "build_retrieval_context", return_value=None),
        patch.object(mock_engine.response_cycle, "run", return_value=cycle_result),
    ):
        _drive(session, {"type": "chat", "id": 1, "text": "corrige example.py"})

    approval = collector.of(protocol.EVT_APPROVAL)[-1]
    job_id = mock_engine.agent_runtime.active_job_id
    assert job_id
    assert mock_engine.agent_runtime.get_job(job_id).pending_patch is not None

    _drive(session, {"type": "reject", "id": 2, "turn_id": approval["turn_id"]})

    rejected = mock_engine.agent_runtime.get_job(job_id)
    assert rejected.status == "blocked"
    assert rejected.blocked_reason == "patch rechazado por usuario"
    assert rejected.requires_approval is False
    assert rejected.pending_patch is None
    assert mock_engine.pending_patch is None
    assert bridge_session._detect_pending_approval(mock_engine) is None  # noqa: SLF001
    assert len(collector.of(protocol.EVT_APPROVAL)) == 1
    assert session.is_awaiting_approval() is False

    session.handle({"type": "status", "id": 3})
    assert collector.of(protocol.EVT_STATUS)[-1]["snapshot"]["pending_approvals_count"] == 0

    session.handle({"type": "reject", "id": 4, "turn_id": approval["turn_id"]})
    assert "Aprobacion rechazada" in collector.of(protocol.EVT_ERROR)[-1]["message"]
    assert mock_engine.agent_runtime.get_job(job_id) == rejected

    reloaded_engine = type(mock_engine)._create_for_project(
        mock_engine.settings,
        mock_engine.project_context.profile.root_path,
    )
    restored_events = Collector()
    restored = BridgeSession(reloaded_engine, restored_events, restore_pending_approval=True)
    assert restored.is_awaiting_approval() is False
    assert restored_events.of(protocol.EVT_APPROVAL) == []


def test_engine_error_emits_error_and_frees_slot():
    engine = FakeEngine(raises=RuntimeError("boom"))
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(session, {"type": "chat", "id": 1, "text": "x"})
    errors = col.of(protocol.EVT_ERROR)
    assert errors and "boom" in errors[0]["message"]
    assert col.of(protocol.EVT_TURN_END)[0]["status"] == protocol.TURN_ERROR
    # el slot se libero: un nuevo chat recibe ack (no busy)
    col.events.clear()
    _drive(session, {"type": "chat", "id": 2, "text": "y"})
    assert any(e["type"] == protocol.EVT_ACK and e.get("id") == 2 for e in col.events)
    assert not col.of(protocol.EVT_BUSY)


def test_cancel_signals_inflight_worker_and_emits_cancelled_terminal_state():
    entered = threading.Event()

    class _Gate(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            entered.set()
            return super().wait(timeout)

    gate = _Gate()
    engine = FakeEngine(response="respuesta tardia", gate=gate)
    col = Collector()
    session = BridgeSession(engine, col)
    session.handle({"type": "chat", "id": 1, "text": "trabaja"})
    assert entered.wait(2)
    assert engine.calls == ["trabaja"]

    session.handle({"type": "cancel", "id": 2, "turn_id": "t1"})
    gate.set()
    session.wait(2)

    assert col.of(protocol.EVT_TURN_END)[0]["status"] == protocol.TURN_CANCELLED
    assert col.of(protocol.EVT_ACK)[-1]["id"] == 2
    assert col.of(protocol.EVT_ACTIVITY)[-1]["kind"] == "cancel"


def test_cancel_event_reaches_cooperative_engine_without_waiting_for_callback():
    started = threading.Event()

    class CooperativeEngine(FakeEngine):
        def process(self, user_input, progress_callback=None, stream_callback=None, attachment_ids=()):
            self.calls.append(user_input)
            started.set()
            while True:
                raise_if_cancelled()
                threading.Event().wait(0.005)

    engine = CooperativeEngine()
    col = Collector()
    session = BridgeSession(engine, col)
    session.handle({"type": "chat", "id": 1, "text": "trabaja"})
    assert started.wait(1)

    session.handle({"type": "cancel", "id": 2})
    session.wait(1)

    assert col.of(protocol.EVT_TURN_END)[0]["status"] == protocol.TURN_CANCELLED


def test_second_chat_is_busy_while_worker_is_running():
    gate = threading.Event()
    engine = FakeEngine(gate=gate)
    col = Collector()
    session = BridgeSession(engine, col)
    session.handle({"type": "chat", "id": 1, "text": "uno"})
    session.handle({"type": "chat", "id": 2, "text": "dos"})
    gate.set()
    session.wait(2)

    assert engine.calls == ["uno"]
    assert col.of(protocol.EVT_BUSY)[0]["id"] == 2


def test_chat_desde_turn_end_conserva_el_slot_y_se_puede_cancelar():
    first_release = threading.Event()
    second_entered = threading.Event()
    second_release = threading.Event()
    col = Collector()

    class Engine(FakeEngine):
        def process(self, user_input, progress_callback=None, stream_callback=None, attachment_ids=()):
            if user_input == "primero":
                first_release.wait(10)
            else:
                second_entered.set()
                second_release.wait(10)
                raise_if_cancelled()
            return "respuesta"

    def emit(event):
        col(event)
        if event["type"] == protocol.EVT_TURN_END and event["turn_id"] == "t1":
            session.handle({"type": "chat", "id": 2, "text": "segundo"})

    session = BridgeSession(Engine(), emit)
    try:
        session.handle({"type": "chat", "id": 1, "text": "primero"})
        first_worker = session._worker
        assert first_worker is not None
        first_release.set()
        assert second_entered.wait(5)
        first_worker.join(5)
        assert not first_worker.is_alive()
        assert session._active_operation_id == "t2"
        session.handle({"type": "cancel", "id": 3, "turn_id": "t2"})
        second_release.set()
        session.wait(5)
        assert not col.of(protocol.EVT_BUSY)
        assert [e["status"] for e in col.of(protocol.EVT_TURN_END)] == [protocol.TURN_OK, protocol.TURN_CANCELLED]
    finally:
        first_release.set()
        second_release.set()
        session.close()


def test_hello_emits_ready_with_protocol_version():
    col = Collector()
    BridgeSession(FakeEngine(), col).handle({"type": "hello", "id": 0})
    ready = col.of(protocol.EVT_READY)
    assert ready and ready[0]["protocol"] == protocol.PROTOCOL_VERSION
    assert ready[0]["capabilities"]["core"]["requests"] == sorted(protocol.CORE_REQUEST_TYPES)
    assert ready[0]["capabilities"]["core"]["events"] == sorted(protocol.CORE_EVENT_TYPES)
    assert ready[0]["capabilities"]["features"] == {
        "turn_outcome": 1,
        "turn_details": 1,
        "mission_mode": 1,
        "mission_mode_limits": 1,
        "turn_routing": 1,
    }


def test_permission_set_requires_one_time_automatic_warning_and_persists(tmp_path):
    store = ConversationScopeStore(tmp_path / "data")
    engine = FakeEngine()
    engine.conversation_scope_store = store
    engine.conversation_scope = store.create("bridge-permission")
    col = Collector()
    session = BridgeSession(engine, col)

    session.handle({"type": "permission.set", "id": 1, "mode": "automatic"})
    assert col.of(protocol.EVT_PERMISSION_WARNING)
    assert engine.conversation_scope.permission_mode is PermissionMode.ASK

    session.handle(
        {
            "type": "permission.set",
            "id": 2,
            "mode": "automatic",
            "warning_accepted": True,
        }
    )
    assert engine.conversation_scope.permission_mode is PermissionMode.AUTOMATIC
    assert store.load("bridge-permission").automatic_warning_accepted is True
    assert col.of(protocol.EVT_CONVERSATION_SCOPE)[-1]["scope"]["permission_mode"] == "automatic"


def test_permission_reduction_during_turn_requires_choice_and_can_apply_next_turn(tmp_path):
    store = ConversationScopeStore(tmp_path / "data")
    scope = store.create("bridge-permission-reduction")
    scope = scope.with_permission_mode(PermissionMode.AUTOMATIC, warning_accepted=True)
    store.save(scope)
    gate = threading.Event()
    engine = FakeEngine(gate=gate)
    engine.conversation_scope_store = store
    engine.conversation_scope = scope
    col = Collector()
    session = BridgeSession(engine, col)
    session.handle({"type": "chat", "id": 1, "text": "trabaja"})

    session.handle({"type": "permission.set", "id": 2, "mode": "ask"})

    decision = col.of(protocol.EVT_PERMISSION_CHANGE)[-1]
    assert decision["status"] == "requires_decision"
    assert decision["choices"] == ["interrupt_now", "next_turn"]
    assert store.load(scope.conversation_id).permission_mode is PermissionMode.AUTOMATIC

    session.handle(
        {
            "type": "permission.set",
            "id": 3,
            "mode": "ask",
            "apply": "next_turn",
        }
    )
    assert col.of(protocol.EVT_PERMISSION_CHANGE)[-1]["status"] == "pending_next_turn"
    gate.set()
    session.wait(2)

    assert store.load(scope.conversation_id).permission_mode is PermissionMode.ASK
    assert col.of(protocol.EVT_PERMISSION_CHANGE)[-1]["status"] == "applied"


def test_tool_run_uses_public_registry_and_emits_structured_result():
    class _Registry:
        def execute(self, name, **kwargs):
            assert name == "read_file"
            assert kwargs == {"_source": "composer", "path": "notes.txt"}
            return ToolResult(name, "ok", "contenido", {"path": "notes.txt"})

    engine = FakeEngine()
    engine.tool_registry = _Registry()
    col = Collector()
    session = BridgeSession(engine, col)
    _drive(
        session,
        {
            "type": "tool.run",
            "id": 8,
            "name": "read_file",
            "args": {"path": "notes.txt"},
        },
    )

    result = col.of(protocol.EVT_TOOL_RESULT)[0]
    assert result["name"] == "read_file"
    assert result["result"]["output"] == "contenido"


def test_tool_run_requires_bound_single_use_approval_and_scrubs_client_boolean(tmp_path):
    target = str(tmp_path / "notes.txt")

    class _Registry:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def execute(self, name, **kwargs):
            assert name == "write_file"
            self.calls.append(dict(kwargs))
            if kwargs.get("approved") is True:
                return ToolResult(name, "ok", "guardado", {"path": target})
            return ToolResult(
                name,
                "blocked",
                "",
                {"path": target, "preview": "+contenido", "strict": True},
                True,
                "approval_required",
            )

    registry = _Registry()
    engine = FakeEngine()
    engine.tool_registry = registry
    col = Collector()
    session = BridgeSession(engine, col)
    args = {"path": target, "content": "contenido", "approved": True}

    _drive(session, {"type": "tool.run", "id": 1, "name": "write_file", "args": args})

    first = col.of(protocol.EVT_TOOL_RESULT)[-1]["result"]
    owner_turn = col.of(protocol.EVT_TOOL_RESULT)[-1]["turn_id"]
    approval_id = first["approval_id"]
    token = first["confirmation_token"]
    assert first["requires_approval"] is True
    assert first["confirm_strict"] is True
    assert "approved" not in registry.calls[0]
    assert session.is_awaiting_approval()
    assert col.of(protocol.EVT_RUNTIME_STATUS)[-1]["status"] == protocol.RUNTIME_AWAITING_APPROVAL
    calls_before = list(engine.calls)
    session.handle({"type": "chat", "id": 99, "text": "no saltar approval"})
    assert engine.calls == calls_before
    assert col.of(protocol.EVT_BUSY)[-1]["id"] == 99

    _drive(
        session,
        {
            "type": "tool.run",
            "id": 2,
            "name": "write_file",
            "args": {"path": target, "content": "contenido"},
            "approval_id": approval_id,
            "confirmation_token": token,
            "turn_id": owner_turn,
        },
    )

    second = col.of(protocol.EVT_TOOL_RESULT)[-1]["result"]
    assert second["status"] == "ok"
    assert registry.calls[1]["approved"] is True

    _drive(
        session,
        {
            "type": "tool.run",
            "id": 3,
            "name": "write_file",
            "args": {"path": target, "content": "contenido"},
            "approval_id": approval_id,
            "confirmation_token": token,
            "turn_id": owner_turn,
        },
    )

    third = col.of(protocol.EVT_TOOL_RESULT)[-1]["result"]
    assert third["requires_approval"] is True
    assert third["approval_id"] != approval_id
    assert "approved" not in registry.calls[2]


def test_shutdown_signals_stop():
    col = Collector()
    assert BridgeSession(FakeEngine(), col).handle({"type": "shutdown", "id": 1}) is False


def test_attachment_only_passes_structured_ids_without_prompt_conversion():
    engine = FakeEngine()
    session = BridgeSession(engine, Collector(), conversation_id="desktop-default")
    _drive(
        session,
        {
            "type": "chat",
            "id": 1,
            "conversation_id": "desktop-default",
            "text": "",
            "attachment_ids": ["att-1", "att-2"],
        },
    )
    assert engine.calls == [""]
    assert engine.attachment_calls == [("att-1", "att-2")]


def test_legacy_attachment_process_fallback_requires_explicit_test_flag():
    class _LegacyEngine:
        def __init__(self) -> None:
            self.pending_patch = None
            self.pending_action = None
            self.pending_plan = None
            self.agent_runtime = None
            self.calls: list[str] = []

        def process(self, text, progress_callback=None, stream_callback=None):
            self.calls.append(text)
            return "ok"

    engine = _LegacyEngine()
    session = BridgeSession(
        engine,
        Collector(),
        conversation_id="desktop-default",
        allow_legacy_attachment_process=True,
    )
    _drive(
        session,
        {
            "type": "chat",
            "id": 1,
            "conversation_id": "desktop-default",
            "text": "",
            "attachment_ids": ["att-1"],
        },
    )
    assert engine.calls == [""]


def test_unknown_request_emits_error():
    col = Collector()
    BridgeSession(FakeEngine(), col).handle({"type": "frobnicate", "id": 9})
    assert col.of(protocol.EVT_ERROR)


def test_status_emits_runtime_snapshot():
    class _Status:
        def to_dict(self):
            return {"active_job_id": None, "running_count": 0}

    class _Runtime:
        def get_status(self):
            return _Status()

    engine = FakeEngine()
    engine.agent_runtime = _Runtime()
    col = Collector()
    BridgeSession(engine, col).handle({"type": "status", "id": 1})
    status = col.of(protocol.EVT_STATUS)
    assert status and status[0]["snapshot"]["running_count"] == 0


def test_draft_reset_stages_shared_with_bridge_turn_stages():
    # El bridge de escritorio y la cara Textual comparten el MISMO contrato de
    # stages: session.py importa turn_stages.DRAFT_RESET_STAGES en vez
    # de mantener una copia local, para que ambas listas no se desincronicen.
    assert bridge_session.DRAFT_RESET_STAGES is turn_stages.DRAFT_RESET_STAGES
    assert bridge_session.DRAFT_RESET_STAGES == frozenset({"model", "revise", "adversarial"})


def test_failed_approval_response_preserves_binding_and_gate():
    engine = FakeEngine(response="pendiente", pending_plan=_Pending(summary="aprobar"))
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    _drive(
        session,
        {"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "prepara"},
    )
    owner_turn = col.of(protocol.EVT_APPROVAL)[-1]["turn_id"]
    engine._raises = RuntimeError("fallo al registrar grant")  # noqa: SLF001 - fake controlado
    _drive(
        session,
        {
            "type": "approve",
            "id": 2,
            "conversation_id": "conv-a",
            "turn_id": owner_turn,
        },
    )
    assert session.is_awaiting_approval()
    assert col.of(protocol.EVT_APPROVAL)[-1]["turn_id"] == owner_turn
    calls_before = list(engine.calls)
    session.handle({"type": "chat", "id": 3, "conversation_id": "conv-a", "text": "no mezclar"})
    assert engine.calls == calls_before
    assert col.of(protocol.EVT_BUSY)[-1]["id"] == 3


def test_cancel_queued_approval_response_keeps_original_gate():
    pool = ConversationRuntimePool(1)
    engine = FakeEngine(response="pendiente", pending_plan=_Pending(summary="aprobar"))
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a", runtime_pool=pool)
    _drive(
        session,
        {"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "prepara"},
    )
    owner_turn = col.of(protocol.EVT_APPROVAL)[-1]["turn_id"]
    assert pool.submit(PoolOperation("blocker", "blocker-op", lambda: None)).accepted
    session.handle(
        {
            "type": "approve",
            "id": 2,
            "conversation_id": "conv-a",
            "turn_id": owner_turn,
        }
    )
    queued = [event for event in col.of(protocol.EVT_RUNTIME_STATUS) if event["status"] == "queued"][-1]
    session.handle(
        {
            "type": "cancel",
            "id": 3,
            "conversation_id": "conv-a",
            "turn_id": queued["turn_id"],
        }
    )
    assert session.is_awaiting_approval()
    assert engine.calls == ["prepara"]
    pool.complete("blocker", "blocker-op")
    session.close()
    pool.close()


def test_cancel_during_pending_detection_wins_before_approval_publish(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    original = bridge_session._detect_pending_approval

    def detect(engine):
        entered.set()
        release.wait(2)
        return original(engine)

    monkeypatch.setattr(bridge_session, "_detect_pending_approval", detect)
    engine = FakeEngine(response="pendiente", pending_plan=_Pending(summary="aprobar"))
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    session.handle({"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "prepara"})
    assert entered.wait(1)
    session.handle({"type": "cancel", "id": 2, "conversation_id": "conv-a", "turn_id": "t1"})
    release.set()
    session.wait(1)
    assert col.of(protocol.EVT_APPROVAL) == []
    assert col.of(protocol.EVT_TURN_END)[-1]["status"] == protocol.TURN_CANCELLED
    assert col.of(protocol.EVT_RUNTIME_STATUS)[-1]["status"] == protocol.RUNTIME_INTERRUPTED


def test_worker_start_failure_has_terminal_event_and_no_pool_leak(monkeypatch):
    def fail_start(thread):
        raise RuntimeError("sin threads")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    engine = FakeEngine()
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    session.handle({"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "hola"})
    assert session.is_busy() is False
    assert session._runtime_pool.state_for("conv-a") == protocol.RUNTIME_IDLE  # noqa: SLF001
    assert col.of(protocol.EVT_TURN_END)[-1]["status"] == protocol.TURN_ERROR
    assert any(event.get("code") == "worker_start_failed" for event in col.of(protocol.EVT_ERROR))
    session.close()


def test_final_binding_sync_failure_cannot_skip_pool_cleanup():
    calls = 0

    def sync(engine):
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise OSError("scope ocupado")

    engine = FakeEngine(response="ok")
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a", sync_engine_bindings=sync)
    _drive(
        session,
        {"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "hola"},
    )
    assert session.is_busy() is False
    assert session._runtime_pool.state_for("conv-a") == protocol.RUNTIME_IDLE  # noqa: SLF001
    assert col.of(protocol.EVT_TURN_END)[-1]["status"] == protocol.TURN_ERROR
    assert any(event.get("code") == "binding_sync_failed" for event in col.of(protocol.EVT_ERROR))


def test_close_survives_failing_cancel_service_and_closes_engine():
    started = threading.Event()

    class _CancelService:
        def cancel_all(self):
            raise OSError("servicio roto")

    class _CancelableEngine(FakeEngine):
        def __init__(self):
            super().__init__()
            self.tool_registry = SimpleNamespace(
                run_command_service=_CancelService(),
                live_file_search_service=None,
            )
            self.close_calls = 0

        def process(self, user_input, progress_callback=None, stream_callback=None, attachment_ids=()):
            started.set()
            while True:
                raise_if_cancelled()
                threading.Event().wait(0.01)

        def close(self):
            self.close_calls += 1

    engine = _CancelableEngine()
    session = BridgeSession(engine, Collector(), conversation_id="conv-a")
    session.handle({"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "largo"})
    assert started.wait(1)
    session.close(timeout=1)
    assert engine.close_calls == 1
    assert session._worker is None  # noqa: SLF001


def test_cancel_during_tool_approval_creation_revokes_grant(monkeypatch):
    class _Registry:
        run_command_service = None
        live_file_search_service = None

        def execute(self, name, **kwargs):
            return ToolResult(
                name,
                "blocked",
                "",
                {"strict": False},
                True,
                "approval_required",
            )

    engine = FakeEngine()
    engine.tool_registry = _Registry()
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    entered = threading.Event()
    release = threading.Event()
    original = session._create_tool_approval  # noqa: SLF001

    def create(*args, **kwargs):
        entered.set()
        release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(session, "_create_tool_approval", create)
    session.handle(
        {
            "type": "tool.run",
            "id": 1,
            "conversation_id": "conv-a",
            "name": "danger",
            "args": {},
        }
    )
    assert entered.wait(1)
    operation_id = next(
        event["operation_id"]
        for event in reversed(col.of(protocol.EVT_RUNTIME_STATUS))
        if event["status"] == protocol.RUNTIME_RUNNING
    )
    session.handle(
        {
            "type": "cancel",
            "id": 2,
            "conversation_id": "conv-a",
            "turn_id": operation_id,
        }
    )
    release.set()
    session.wait(1)
    result = col.of(protocol.EVT_TOOL_RESULT)[-1]["result"]
    assert result == {"status": "cancelled", "blocked_reason": "cancelled"}
    assert session._tool_approvals == {}  # noqa: SLF001
    assert col.of(protocol.EVT_RUNTIME_STATUS)[-1]["status"] == protocol.RUNTIME_INTERRUPTED


def test_close_defers_engine_release_until_uncooperative_worker_exits():
    gate = threading.Event()
    closed = threading.Event()
    engine = FakeEngine(gate=gate)
    engine.close = closed.set
    session = BridgeSession(engine, Collector(), conversation_id="conv-a")
    session.handle({"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "largo"})
    while not engine.calls:
        threading.Event().wait(0.005)
    session.close(timeout=0.01)
    assert closed.is_set() is False
    gate.set()
    assert closed.wait(1)


def test_approved_tool_commit_wins_over_late_cancel(monkeypatch, tmp_path):
    target = str(tmp_path / "out.txt")

    class _Registry:
        run_command_service = None
        live_file_search_service = None

        def __init__(self):
            self.approved_calls = 0

        def execute(self, name, **kwargs):
            if kwargs.get("approved") is True:
                self.approved_calls += 1
                return ToolResult(name, "ok", "EXECUTED", {"path": target})
            return ToolResult(
                name,
                "blocked",
                "",
                {"path": target, "strict": False},
                True,
                "approval_required",
            )

    engine = FakeEngine()
    registry = _Registry()
    engine.tool_registry = registry
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    _drive(
        session,
        {"type": "tool.run", "id": 1, "conversation_id": "conv-a", "name": "write", "args": {}},
    )
    blocked = col.of(protocol.EVT_TOOL_RESULT)[-1]
    approval_id = blocked["result"]["approval_id"]
    owner_turn = blocked["turn_id"]
    claimed = threading.Event()
    release = threading.Event()
    original = session._consume_tool_approval  # noqa: SLF001

    def consume(*args, **kwargs):
        result = original(*args, **kwargs)
        if result:
            claimed.set()
            release.wait(2)
        return result

    monkeypatch.setattr(session, "_consume_tool_approval", consume)
    session.handle(
        {
            "type": "tool.run",
            "id": 2,
            "conversation_id": "conv-a",
            "name": "write",
            "args": {},
            "approval_id": approval_id,
            "turn_id": owner_turn,
        }
    )
    assert claimed.wait(1)
    operation_id = next(
        event["operation_id"]
        for event in reversed(col.of(protocol.EVT_RUNTIME_STATUS))
        if event["status"] == protocol.RUNTIME_RUNNING
    )
    session.handle({"type": "cancel", "id": 3, "conversation_id": "conv-a", "turn_id": operation_id})
    release.set()
    session.wait(1)
    assert registry.approved_calls == 1
    assert col.of(protocol.EVT_TOOL_RESULT)[-1]["result"]["status"] == "ok"
    cancel = [event for event in col.of(protocol.EVT_ACTIVITY) if event["kind"] == "cancel"][-1]
    assert cancel["payload"]["status"] == "too_late"


def test_runtime_approval_commit_wins_over_late_cancel(monkeypatch, tmp_path):
    pending = {
        "kind": "cloud_fallback",
        "confirm_strict": False,
        "summary": "envio aprobado",
        "job_id": "job-1",
        "egress": {
            "provider": "provider",
            "model": "model",
            "attempt_id": "attempt-1",
            "destination": "api",
            "retention": "request_only",
            "delivery": "json",
            "attachments": [],
            "manifests": [],
        },
    }
    entered = threading.Event()
    release = threading.Event()

    class _ApprovalPort:
        effect = False

        def resolve(self, engine, scope, **kwargs):
            entered.set()
            release.wait(2)
            self.effect = True
            return "resuelto"

    port = _ApprovalPort()
    monkeypatch.setattr(
        bridge_session, "_detect_pending_approval", lambda engine, **kwargs: None if port.effect else pending
    )
    engine = FakeEngine(response="pendiente")
    engine.conversation_scope = ConversationScope("conv-a", tmp_path)
    col = Collector()
    session = BridgeSession(
        engine,
        col,
        conversation_id="conv-a",
        runtime_approvals=port,
    )
    _drive(session, {"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "prepara"})
    session.handle(
        {
            "type": "approve",
            "id": 2,
            "conversation_id": "conv-a",
            "turn_id": "t1",
            "job_id": "job-1",
        }
    )
    assert entered.wait(1)
    session.handle({"type": "cancel", "id": 3, "conversation_id": "conv-a", "turn_id": "t2"})
    release.set()
    session.wait(1)
    assert port.effect is True
    turn = next(event for event in col.of(protocol.EVT_TURN_END) if event["turn_id"] == "t2")
    assert turn["status"] == protocol.TURN_OK
    cancel = [event for event in col.of(protocol.EVT_ACTIVITY) if event["kind"] == "cancel"][-1]
    assert cancel["payload"]["status"] == "too_late"


def test_cancel_before_runtime_approval_commit_prevents_port_call(monkeypatch, tmp_path):
    pending = {
        "kind": "cloud_fallback",
        "confirm_strict": False,
        "summary": "envio pendiente",
        "job_id": "job-1",
    }
    called = threading.Event()

    class _ApprovalPort:
        def resolve(self, engine, scope, **kwargs):
            called.set()
            return "no debe ejecutarse"

    monkeypatch.setattr(bridge_session, "_detect_pending_approval", lambda engine, **kwargs: pending)
    engine = FakeEngine(response="pendiente")
    engine.conversation_scope = ConversationScope("conv-a", tmp_path)
    col = Collector()
    session = BridgeSession(
        engine,
        col,
        conversation_id="conv-a",
        runtime_approvals=_ApprovalPort(),
    )
    _drive(session, {"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "prepara"})
    entered = threading.Event()
    release = threading.Event()
    original = session._commit_side_effect  # noqa: SLF001

    def commit(cancel_event, operation_id):
        entered.set()
        release.wait(2)
        return original(cancel_event, operation_id)

    monkeypatch.setattr(session, "_commit_side_effect", commit)
    session.handle(
        {
            "type": "approve",
            "id": 2,
            "conversation_id": "conv-a",
            "turn_id": "t1",
            "job_id": "job-1",
        }
    )
    assert entered.wait(1)
    session.handle({"type": "cancel", "id": 3, "conversation_id": "conv-a", "turn_id": "t2"})
    release.set()
    session.wait(1)
    assert called.is_set() is False
    turn = next(event for event in col.of(protocol.EVT_TURN_END) if event["turn_id"] == "t2")
    assert turn["status"] == protocol.TURN_CANCELLED


def test_renderer_approved_boolean_cannot_bypass_workspace_grant(tmp_path):
    class _Registry:
        run_command_service = None
        live_file_search_service = None

        def __init__(self):
            self.calls = []

        def execute(self, name, **kwargs):
            self.calls.append((name, kwargs))
            return ToolResult(name, "ok", "EXECUTED", {})

    engine = FakeEngine()
    registry = _Registry()
    engine.tool_registry = registry
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    _drive(
        session,
        {
            "type": "working_directory.add",
            "id": 1,
            "conversation_id": "conv-a",
            "path": str(tmp_path),
            "approved": True,
        },
    )
    assert registry.calls == []
    assert "approval_id" in col.of(protocol.EVT_ERROR)[-1]["message"]


def test_worker_closes_engine_when_reaper_thread_cannot_start(monkeypatch):
    gate = threading.Event()
    closed = threading.Event()
    engine = FakeEngine(gate=gate)
    engine.close = closed.set
    session = BridgeSession(engine, Collector(), conversation_id="conv-a")
    original_start = threading.Thread.start

    def start(thread):
        if thread.name.startswith("nexo-bridge-close-"):
            raise RuntimeError("sin reaper")
        return original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    session.handle({"type": "chat", "id": 1, "conversation_id": "conv-a", "text": "largo"})
    while not engine.calls:
        threading.Event().wait(0.005)
    session.close(timeout=0.01)
    assert closed.is_set() is False
    gate.set()
    assert closed.wait(1)


def test_cancel_after_tool_approval_is_published_revokes_it_and_frees_the_session():
    """Cancelar un guardado pendiente (operacion ya terminal) revoca la aprobacion: no deja la sesion ocupada."""

    class _Registry:
        run_command_service = None
        live_file_search_service = None

        def execute(self, name, **kwargs):
            return ToolResult(name, "blocked", "", {"strict": False}, True, "approval_required")

    engine = FakeEngine()
    engine.tool_registry = _Registry()
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    session.handle({"type": "tool.run", "id": 1, "conversation_id": "conv-a", "name": "danger", "args": {}})
    session.wait(1)
    assert session._tool_approvals and session.is_busy()  # noqa: SLF001
    operation_id = next(iter(session._tool_approvals.values()))[5]  # noqa: SLF001
    session.handle({"type": "cancel", "id": 2, "conversation_id": "conv-a", "turn_id": operation_id})
    session.wait(1)
    assert session._tool_approvals == {}  # noqa: SLF001
    assert session.is_busy() is False


def test_permission_degradation_reaches_only_its_desktop_and_detaches():
    engine = FakeEngine()
    bus = EventBus()
    engine.event_bus = bus
    col = Collector()
    session = BridgeSession(engine, col)
    cid = session.conversation_id

    def emit(conversation_id):
        bus.emit(
            AgentEvent(
                event_type="permission_degraded",
                source="filesystem_scope",
                severity="warning",
                payload={"conversation_id": conversation_id, "cause": "missing", "reason": "untrusted text"},
            )
        )

    emit("another-conversation")
    assert not col.of(protocol.EVT_PERMISSION_WARNING)
    emit(cid)
    assert col.of(protocol.EVT_PERMISSION_CHANGE)[-1]["mode"] == "ask"
    warning = col.of(protocol.EVT_PERMISSION_WARNING)[-1]
    assert warning["mode"] == "ask"
    assert "scope.json ausente" in warning["warning"]
    assert "untrusted text" not in warning["warning"]
    session.handle({"type": "shutdown", "id": 99})
    emit(cid)
    assert len(col.of(protocol.EVT_PERMISSION_WARNING)) == 1


@pytest.mark.parametrize("name", ["add_working_directory", "open_as_project"])
def test_tool_run_workspace_path_survives_grant_roundtrip(tmp_path, name):
    class Registry:
        run_command_service = None
        live_file_search_service = None

        def __init__(self):
            self.calls = []

        def execute(self, tool, **kwargs):
            self.calls.append((tool, kwargs))
            if not kwargs.get("approved"):
                return ToolResult(tool, "blocked", requires_approval=True)
            return ToolResult(tool, "ok")

    engine = FakeEngine()
    engine.tool_registry = registry = Registry()
    col = Collector()
    session = BridgeSession(engine, col, conversation_id="conv-a")
    request = {
        "type": "tool.run",
        "id": "path-first",
        "conversation_id": "conv-a",
        "name": name,
        "args": {"path": str(tmp_path)},
    }
    _drive(session, request)
    pending = col.of(protocol.EVT_TOOL_RESULT)[-1]
    assert registry.calls == []
    assert pending["result"]["artifacts"]["path"] == str(tmp_path)
    assert pending["result"]["requires_approval"] is True
    _drive(
        session,
        {
            **request,
            "id": "path-confirmed",
            "approval_id": pending["result"]["approval_id"],
            "turn_id": pending["turn_id"],
        },
    )
    assert registry.calls[-1][1]["path"] == str(tmp_path)
    assert registry.calls[-1][1]["approved"] is True
    assert col.of(protocol.EVT_TOOL_RESULT)[-1]["result"]["status"] == "ok"
    assert not session.is_busy()
