"""Pruebas de correlacion de 6 eslabones, propagacion entre hilos, redaccion y OTel opt-in (I9.3)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from nexo.bridge.intercom import BridgeIntercomCoordinator
from nexo.bridge.production_services import ConversationCatalogLifecycleAdapter
from nexo.conversation_bus import IntercomTurnResult
from nexo.conversation_catalog import ConversationCatalog
from nexo.conversation_scope import ConversationScopeStore
from nexo.egress_policy import EgressGrant
from nexo.trace_correlation import (
    OTEL_SEMCONV_REVISION,
    TRACE_LINK_KINDS,
    TRACE_SCHEMA_VERSION,
    CorrelatedTraceRecorder,
    TraceContext,
)


def test_correlated_trace_links_redaction_and_default_export_off(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NEXO_TRACE_EXPORT_ENABLED", raising=False)
    monkeypatch.delenv("NEXO_PRIVACY_STRICT", raising=False)

    root_ctx = TraceContext.root(conversation_id="conv-1", turn_id="turn-9")
    recorder = CorrelatedTraceRecorder(trace_id=root_ctx.trace_id)
    assert recorder.export_enabled is False

    # Registra los 6 eslabones requeridos con datos senuelo que deben excluirse / redactarse
    secret_prompt = "PROMPT SECRET sk-ant-canary1234567890"
    secret_err = "fallo Authorization: Bearer ghp_canarysecret0001"
    s_turn = recorder.record_link(
        "turn",
        span_id=root_ctx.span_id,
        status="ok",
        attributes={"conversation_id": "conv-1", "turn_id": "turn-9", "prompt": secret_prompt, "baggage": "x=y"},
    )
    child_ctx = root_ctx.child(child_id="sub-1", conversation_id="conv-2")
    s_child = recorder.record_link(
        "child",
        span_id=child_ctx.span_id,
        parent_span_id=s_turn.span_id,
        attributes={"child_id": "sub-1", "thread_id": "conv-2", "args": {"secret": "leak"}},
    )
    recorder.record_link(
        "tool",
        parent_span_id=s_child.span_id,
        attributes={"tool_name": "read_file", "result": "RAW FILE CONTENT MUST NOT EXPORT"},
    )
    recorder.record_link(
        "provider",
        parent_span_id=s_turn.span_id,
        status=secret_err,
        attributes={"provider": "ollama", "model": "llama3.2", "alias": "local_default"},
    )
    recorder.record_link(
        "cost",
        parent_span_id=s_turn.span_id,
        attributes={"prompt_tokens": 120, "output_tokens": 45, "estimated_cost_usd": 0.0},
    )
    recorder.record_link(
        "verification",
        parent_span_id=s_turn.span_id,
        attributes={"verification_status": "pass"},
    )

    assert recorder.covered_links() == TRACE_LINK_KINDS
    payload = recorder.to_otel_payload()
    assert payload["schema"] == TRACE_SCHEMA_VERSION
    assert payload["otel_semconv_version"] == OTEL_SEMCONV_REVISION

    serialized = json.dumps(payload, ensure_ascii=False)
    assert "sk-ant-canary1234567890" not in serialized
    assert "ghp_canarysecret0001" not in serialized
    assert "RAW FILE CONTENT" not in serialized
    assert '"baggage"' not in serialized
    assert '"prompt"' not in serialized

    # Exportador apagado por defecto: no escribe localmente y rechaza remoto
    assert recorder.export_local_jsonl(tmp_path) is None
    with pytest.raises(PermissionError, match="deshabilitado por defecto"):
        recorder.export_remote(
            destination="https://otel.example/v1/traces",
            grant=EgressGrant(
                component="telemetry",
                destination="https://otel.example/v1/traces",
                purpose="traces",
                data_categories=("release_metadata",),
                expires_at=time.time() + 60.0,
            ),
        )


def test_remote_otel_export_enforces_i4_and_privacy_strict(tmp_path: Path, monkeypatch) -> None:
    recorder = CorrelatedTraceRecorder(trace_id="0" * 32, export_enabled=True)
    ctx = TraceContext(trace_id="0" * 32, span_id="1" * 16, conversation_id="conv-a", turn_id="t1")
    recorder.record_link("turn", span_id=ctx.span_id)

    # Local JSONL cuando explicitamente opt-in si escribe
    local_file = recorder.export_local_jsonl(tmp_path)
    assert local_file is not None and local_file.is_file()

    # Remoto sin grant falla cerrado por I4
    with pytest.raises(PermissionError, match="bloqueada"):
        recorder.export_remote(destination="https://otel.example/v1/traces", grant=None)

    # Remoto con grant valido pasa SOLO cuando no hay privacy_strict
    sent: list[tuple[str, dict[str, object]]] = []
    grant = EgressGrant(
        component="telemetry",
        destination="https://otel.example/v1/traces",
        purpose="traces",
        data_categories=("release_metadata",),
        expires_at=time.time() + 60.0,
    )
    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "privacy_strict")
    with pytest.raises(PermissionError, match="bloqueada"):
        recorder.export_remote(destination="https://otel.example/v1/traces", grant=grant)

    monkeypatch.setenv("NEXO_MODEL_PRIVACY_MODE", "hybrid")
    recorder.export_remote(
        destination="https://otel.example/v1/traces",
        grant=grant,
        parent_context=ctx,
        sender=lambda dest, body, _headers: sent.append((dest, body)),
    )
    assert len(sent) == 1
    assert sent[0][0] == "https://otel.example/v1/traces"


def test_trace_id_propagates_across_intercom_thread_handoff(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    ws_dir = tmp_path / "proj"
    ws_dir.mkdir()
    scope_store = ConversationScopeStore(data_dir)
    catalog = ConversationCatalog(scope_store)
    src = catalog.create("src-trace", title="Padre", activate=True).conversation_id
    tgt = catalog.create("tgt-trace", title="Hijo", activate=False).conversation_id
    scope_store.update(src, lambda s: s.open_as_project(ws_dir, data_root=data_dir))
    scope_store.update(tgt, lambda s: s.open_as_project(ws_dir, data_root=data_dir))

    class _FakePool:
        _lock = threading.RLock()

        def state_for(self, _cid):
            return "idle"

        def run_delegated_with_slot_loan(self, _src, _tgt, fn):
            return fn()

    class _FakeSession:
        def __init__(self, conv_id: str) -> None:
            self.conversation_id = conv_id

        def run_intercom_turn(self, _text: str, **_kwargs):
            return IntercomTurnResult("ok", reply="respuesta hijo trazada")

    emitted: list[dict[str, object]] = []
    coordinator = BridgeIntercomCoordinator(
        data_root=data_dir,
        lifecycle=ConversationCatalogLifecycleAdapter(catalog),
        pool=_FakePool(),  # type: ignore[arg-type]
        scope_for=scope_store.load,
        session_for=lambda cid: _FakeSession(cid),  # type: ignore[arg-type]
        emit=emitted.append,
        active_conversation_id=lambda: src,
        register_known=lambda _cid: None,
        persist_state=lambda: None,
        emit_catalog=lambda: None,
        session_if_loaded=lambda cid: _FakeSession(cid),  # type: ignore[arg-type]
    )
    coordinator.bus.register_link(
        src,
        tgt,
        project_id=str(scope_store.load(src).project_id or ws_dir),
        parent_permission_mode="ask",
        title="Hijo",
    )
    result = coordinator.dispatch_intercom_turn(
        src,
        tgt,
        objective="revisar traza",
        trace_id="ab" * 16,
        parent_span_id="cd" * 8,
    )
    assert result["trace_id"] == "ab" * 16
    assert result["correlation_id"]
    replies = coordinator.bus.read_inbox(src, include_processed=True)
    assert len(replies) == 1
    assert replies[0].trace_id == "ab" * 16
    assert replies[0].parent_span_id == "cd" * 8
