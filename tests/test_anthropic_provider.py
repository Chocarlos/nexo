from __future__ import annotations

import hashlib
import io
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from nexo.activity import ActivityLogger
from nexo.cancellation import OperationCancelled, cancellation_scope
from nexo.config import Settings
from nexo.conversation_scope import PermissionMode
from nexo.jobs import AgentJob, JobStatus
from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import (
    AttachmentBinding,
    AttachmentContent,
    AttachmentDelivery,
    AttachmentDeliveryMetadata,
    AttachmentDeliveryStream,
    ModelContentKind,
    ModelMessage,
    ModelRequest,
    NonFallbackProviderError,
    ProviderError,
    TextContent,
)
from nexo.llm_providers.factory import ProviderRegistry
from nexo.model_caller import CloudFallbackApprovalRequest, CloudFallbackApprovalRequired, ModelCaller
from nexo.model_selection import ModelSelectionPolicy
from nexo.models import ModelRegistry
from nexo.provider_egress import EgressApprovalRequired, PermissionModeEgressDecisionPort
from nexo.runtime.approvals import ApprovalGate
from nexo.runtime.storage import JobStore


class _FakeAnthropicHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    @property
    def state(self) -> SimpleNamespace:
        return self.server.state  # type: ignore[attr-defined,no-any-return]

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: int, body: bytes, *, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self.state.requests.append(("GET", self.path, dict(self.headers), b""))
        if self.path.startswith("/v1/models"):
            self._send_json(
                200,
                {
                    "data": [
                        {
                            "id": "claude-test",
                            "display_name": "Claude Test",
                            "capabilities": self.state.model_capabilities,
                        }
                    ],
                    "has_more": False,
                    "last_id": "claude-test",
                },
            )
            return
        self._send_json(404, {"type": "error", "error": {"type": "not_found_error"}})

    def do_POST(self) -> None:  # noqa: N802
        body = self._body()
        self.state.requests.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/v1/files":
            status = self.state.file_status
            if status != 200:
                self._send_json(status, {"type": "error", "error": {"type": "not_found_error"}})
                return
            if self.state.file_response_mode == "invalid_json":
                self._send_bytes(200, b"not-json")
                return
            if self.state.file_response_mode == "missing_id":
                self._send_json(200, {"type": "file", "filename": "nexo.pdf"})
                return
            self._send_json(
                200,
                {
                    "id": "file_test_1",
                    "type": "file",
                    "filename": "nexo.pdf",
                    "mime_type": "application/pdf",
                    "size_bytes": len(body),
                },
            )
            return
        if self.path != "/v1/messages":
            self._send_json(404, {"type": "error", "error": {"type": "not_found_error"}})
            return
        if self.state.message_status != 200:
            self._send_json(
                self.state.message_status,
                {
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": self.state.reflected_secret},
                },
            )
            return
        payload = json.loads(body)
        self.state.message_payloads.append(payload)
        if payload.get("stream"):
            rendered = (
                b'event: message_start\r\ndata: {"type":"message_start","message":{"content":[],"usage":{"input_tokens":7,"output_tokens":0}}}\r\n\r\n'
                b'event: ping\r\ndata: {"type":"ping"}\r\n\r\n'
                b'event: content_block_start\r\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\r\n\r\n'
                b'event: content_block_delta\r\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hola "}}\r\n\r\n'
                b'event: content_block_delta\r\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"mundo"}}\r\n\r\n'
                b'event: message_delta\r\ndata: {"type":"message_delta","usage":{"output_tokens":5}}\r\n\r\n'
                b'event: message_stop\r\ndata: {"type":"message_stop"}\r\n\r\n'
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(rendered)))
            self.end_headers()
            self.wfile.write(rendered)
            return
        self._send_json(
            200,
            {
                "id": "msg_test",
                "type": "message",
                "content": [{"type": "text", "text": "respuesta"}],
                "usage": {"input_tokens": 9, "output_tokens": 4},
            },
        )

    def do_DELETE(self) -> None:  # noqa: N802
        self.state.requests.append(("DELETE", self.path, dict(self.headers), b""))
        status = self.state.delete_statuses.pop(0) if self.state.delete_statuses else 200
        if status != 200:
            self._send_json(status, {"type": "error", "error": {"type": "api_error"}})
            return
        self._send_json(200, {"id": "file_test_1", "type": "file_deleted"})


@pytest.fixture
def anthropic_server():
    state = SimpleNamespace(
        requests=[],
        message_payloads=[],
        file_status=200,
        message_status=200,
        delete_statuses=[],
        reflected_secret="",
        file_response_mode="ok",
        model_capabilities={
            "files": {"supported": True},
            "image_input": {"supported": True},
            "pdf_input": {"supported": True},
            "effort": {
                "supported": True,
                "low": {"supported": True},
                "medium": {"supported": True},
                "high": {"supported": True},
                "xhigh": {"supported": True},
            },
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAnthropicHandler)
    server.state = state  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class _AttachmentPort:
    def __init__(self, data: bytes, *, media_type: str, display_name: str) -> None:
        self.data = data
        self.metadata = AttachmentDeliveryMetadata(
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            media_type=media_type,
            display_name=display_name,
        )

    def describe(self, *, attachment_id: str, conversation_id: str) -> AttachmentDeliveryMetadata:
        assert attachment_id == "att-1"
        assert conversation_id == "conversation-1"
        return self.metadata

    @contextmanager
    def open_stream(self, *, attachment_id: str, conversation_id: str, expected: AttachmentDeliveryMetadata):
        metadata = self.describe(attachment_id=attachment_id, conversation_id=conversation_id)
        assert metadata == expected
        yield AttachmentDeliveryStream(
            stream=io.BytesIO(self.data),
            sha256=metadata.sha256,
            size_bytes=metadata.size_bytes,
            media_type=metadata.media_type,
            display_name=metadata.display_name,
        )


def _provider(base_url: str, **kwargs: object) -> AnthropicProvider:
    kwargs.setdefault("declared_capabilities", ("chat", "streaming", "image", "pdf", "files"))
    return AnthropicProvider(alias="cloud_fallback", model="claude-test", base_url=base_url, **kwargs)


def _request(*, messages: list[object] | None = None, **kwargs: object) -> ModelRequest:
    return ModelRequest(
        alias="cloud_fallback",
        model="claude-test",
        messages=messages or [{"role": "user", "content": "hola"}],
        max_output_tokens=128,
        **kwargs,
    )


def _attachment(
    kind: ModelContentKind,
    *,
    delivery: AttachmentDelivery,
    attachment_id: str = "att-1",
) -> AttachmentContent:
    return AttachmentContent(
        attachment_id=attachment_id,
        conversation_id="conversation-1",
        media_type="caller-controlled/ignored",
        display_name="caller-controlled.txt",
        kind=kind,
        delivery=delivery,
        purpose="analisis",
        retention="request",
    )


def _two_file_message() -> ModelMessage:
    return ModelMessage(
        role="user",
        content=(
            _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES, attachment_id="att-1"),
            _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES, attachment_id="att-2"),
        ),
    )


class _MultiAttachmentPort:
    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads
        self.metadata_by_id = {
            attachment_id: AttachmentDeliveryMetadata(
                sha256=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                media_type="application/pdf",
                display_name=f"{attachment_id}.pdf",
            )
            for attachment_id, data in payloads.items()
        }

    def describe(self, *, attachment_id: str, conversation_id: str) -> AttachmentDeliveryMetadata:
        assert conversation_id == "conversation-1"
        return self.metadata_by_id[attachment_id]

    @contextmanager
    def open_stream(self, *, attachment_id: str, conversation_id: str, expected: AttachmentDeliveryMetadata):
        metadata = self.describe(attachment_id=attachment_id, conversation_id=conversation_id)
        assert metadata == expected
        yield AttachmentDeliveryStream(stream=io.BytesIO(self.payloads[attachment_id]), **metadata.__dict__)


def test_text_message_usage_headers_and_effort(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    response = _provider(base_url).generate(_request(reasoning_effort="medium"))

    assert response.content == "respuesta"
    assert (response.prompt_tokens, response.output_tokens) == (9, 4)
    method, path, headers, _body = state.requests[0]
    assert (method, path) == ("POST", "/v1/messages")
    assert headers["x-api-key"] == "sk-ant-test-secret-123456789"
    assert headers["anthropic-version"] == "2023-06-01"
    assert state.message_payloads[0]["output_config"] == {"effort": "medium"}


def test_effort_none_is_omitted(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    _provider(base_url).generate(_request(reasoning_effort="none"))
    assert "output_config" not in state.message_payloads[0]


def test_streaming_sse_accumulates_usage_and_callback(monkeypatch, anthropic_server) -> None:
    base_url, _state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    chunks: list[str] = []
    response = _provider(base_url).generate(_request(stream_callback=chunks.append))
    assert response.content == "hola mundo"
    assert chunks == ["hola ", "mundo"]
    assert (response.prompt_tokens, response.output_tokens) == (7, 5)


def test_models_api_parses_declared_capabilities(monkeypatch, anthropic_server) -> None:
    base_url, _state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    models = _provider(base_url).list_models()
    assert models[0].model == "claude-test"
    assert {"image", "pdf", "files", "effort:xhigh"}.issubset(models[0].capabilities)


def test_models_explicit_false_revokes_static_native_capabilities(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    state.model_capabilities = {
        "files": {"supported": False},
        "image_input": {"supported": False},
        "pdf_input": {"supported": False},
    }

    provider = _provider(base_url)
    models = provider.list_models()

    assert models[0].capabilities == ("chat", "streaming")


@pytest.mark.parametrize(
    ("kind", "media_type", "expected_type"),
    [
        (ModelContentKind.IMAGE, "image/png", "image"),
        (ModelContentKind.PDF, "application/pdf", "document"),
    ],
)
def test_inline_attachment_uses_authoritative_stream_metadata(
    monkeypatch,
    anthropic_server,
    kind: ModelContentKind,
    media_type: str,
    expected_type: str,
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"synthetic-bytes", media_type=media_type, display_name="safe.bin")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(role="user", content=(_attachment(kind, delivery=AttachmentDelivery.INLINE),))
    _provider(base_url, attachment_port=port, egress_port=egress).generate(
        _request(messages=[message], permission_mode="automatic")
    )
    block = state.message_payloads[0]["messages"][0]["content"][0]
    assert block["type"] == expected_type
    assert block["source"]["media_type"] == media_type
    assert "caller-controlled" not in json.dumps(state.message_payloads[0])


@pytest.mark.parametrize(
    ("kind", "media_type", "expected_type"),
    [
        (ModelContentKind.IMAGE, "image/png", "image"),
        (ModelContentKind.PDF, "application/pdf", "document"),
    ],
)
def test_default_provider_executes_static_native_capabilities_without_models_contact(
    monkeypatch,
    anthropic_server,
    kind: ModelContentKind,
    media_type: str,
    expected_type: str,
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    attachment_port = _AttachmentPort(b"native", media_type=media_type, display_name="safe.bin")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    provider = AnthropicProvider(
        alias="cloud_fallback",
        model="claude-test",
        base_url=base_url,
        attachment_port=attachment_port,
        egress_port=egress,
    )
    message = ModelMessage(role="user", content=(_attachment(kind, delivery=AttachmentDelivery.INLINE),))

    provider.generate(_request(messages=[message], permission_mode="automatic"))

    assert {"image", "pdf"}.issubset(provider.capabilities())
    assert not any(method == "GET" and path.startswith("/v1/models") for method, path, *_ in state.requests)
    assert state.message_payloads[0]["messages"][0]["content"][0]["type"] == expected_type


def test_capability_gate_happens_before_network(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(TextContent("analiza"), _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.INLINE)),
    )
    with pytest.raises(NonFallbackProviderError, match="no declara capacidad pdf"):
        _provider(
            base_url,
            attachment_port=port,
            egress_port=egress,
            declared_capabilities=("chat",),
        ).generate(_request(messages=[message]))
    assert state.requests == []


def test_inline_attachment_requires_authoritative_approval_before_network(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="source-name.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.INLINE),),
    )

    with pytest.raises(EgressApprovalRequired) as raised:
        _provider(base_url, attachment_port=port, egress_port=egress).generate(
            _request(messages=[message], permission_mode="ask", operation_id="op-inline")
        )

    assert state.requests == []
    manifest = raised.value.manifests()[0]
    assert manifest["display_name"] == "source-name.pdf"
    assert manifest["size_bytes"] == 3
    assert manifest["destination"] == base_url
    assert manifest["retention"] == "request"
    assert manifest["delivery"] == "inline"


def test_outer_cloud_grant_survives_provider_attachment_approval(
    monkeypatch,
    anthropic_server,
    tmp_path,
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    settings = Settings(
        allow_cloud_fallback=True,
        ask_before_cloud=True,
        ollama_base_url=base_url,
    )
    registry = ModelRegistry.from_payload(
        {
            "model_selection": {
                "mode": "manual",
                "default_backend": "cloud_fallback",
                "allow_runtime_switching": False,
                "fallback_order": ["cloud_fallback"],
            },
            "local_default": {"provider": "ollama", "model": "local"},
            "local_fast": {"provider": "ollama", "model": "local"},
            "cloud_fallback": {
                "provider": "anthropic",
                "model": "claude-test",
                "base_url": base_url,
            },
        },
        fallback_model="local",
    )
    attachment_port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    client = MagicMock()
    client.list_models.return_value = ("local",)
    providers = ProviderRegistry.from_settings(
        settings,
        registry,
        ollama_client=client,
        attachment_port=attachment_port,
        egress_port=egress,
    )
    caller = ModelCaller(
        client=client,
        settings=settings,
        model_registry=registry,
        providers=providers,
        selection_policy=ModelSelectionPolicy(settings=settings, model_registry=registry, providers=providers),
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
        attachment_port=attachment_port,
        egress_port=egress,
    )
    caller.permission_scope_resolver = SimpleNamespace(
        conversation_scope=SimpleNamespace(conversation_id="conversation-1", permission_mode=PermissionMode.ASK)
    )
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.INLINE),),
    )

    with pytest.raises(CloudFallbackApprovalRequired) as outer:
        caller.call_model((message,), "cloud_fallback")
    preview = outer.value.request.attachments[0].to_dict()
    assert preview["attachment_id"] == "att-1"
    assert preview["conversation_id"] == "conversation-1"
    assert preview["sha256"] == hashlib.sha256(b"pdf").hexdigest()
    assert preview["content_digest"] == preview["sha256"]
    outer_manifest = outer.value.request.to_dict()
    assert outer_manifest["conversation_id"] == "conversation-1"
    assert outer_manifest["destination"] == base_url
    assert outer_manifest["retention"] == "request"
    assert outer_manifest["delivery"] == "inline"
    assert outer_manifest["attachment_count"] == 1
    assert outer_manifest["attachments"] == [preview]
    assert "preview_rendered" not in outer_manifest
    assert "redacted_payload_preview" not in outer_manifest
    manifest_job = AgentJob(
        job_id="job_cloud_attachment_manifest",
        kind="cloud_fallback",
        objective="persistir manifest",
        input_query="analizar PDF",
        artifacts={"cloud_fallback_approval": outer_manifest},
    )
    manifest_store = JobStore(tmp_path / "manifest-jobs")
    manifest_store.save(manifest_job)
    persisted_manifest = manifest_store.get(manifest_job.job_id).artifacts["cloud_fallback_approval"]
    assert isinstance(persisted_manifest, dict)
    reloaded_manifest = CloudFallbackApprovalRequest.from_dict(persisted_manifest)
    assert reloaded_manifest.conversation_id == "conversation-1"
    assert reloaded_manifest.attachments == outer.value.request.attachments
    mutated_manifest = json.loads(json.dumps(outer_manifest))
    mutated_attachment = mutated_manifest["attachments"][0]
    mutated_attachment.update(
        {
            "attachment_id": "att-mutated",
            "display_name": "other.pdf",
            "size_bytes": 4,
            "sha256": hashlib.sha256(b"evil").hexdigest(),
            "content_digest": hashlib.sha256(b"evil").hexdigest(),
        }
    )
    with pytest.raises(ValueError, match="attachment_manifest_hash"):
        CloudFallbackApprovalRequest.from_dict(mutated_manifest)
    assert state.requests == []

    cloud_job = AgentJob(
        job_id="job_outer_cloud_gate",
        kind="cloud_fallback",
        objective="aprobar cloud",
        input_query="analizar PDF",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
        artifacts={
            "cloud_fallback_approval": outer.value.request.to_dict(),
            "pending_action": caller.cloud_fallback_pending_action(outer.value.request),
        },
    )
    assert caller.stage_cloud_fallback_approval_from_job(cloud_job, outer.value.request)
    cloud_job = ApprovalGate().approve(cloud_job)
    cloud_store = JobStore(tmp_path / "cloud-gate-jobs")
    cloud_store.save(cloud_job)
    cloud_job = cloud_store.get(cloud_job.job_id)
    assert caller.grant_cloud_fallback_once_from_job(cloud_job) == outer.value.request.attempt_id
    with pytest.raises(EgressApprovalRequired) as provider_gate:
        caller.call_model((message,), "cloud_fallback")
    assert state.requests == []

    job = AgentJob(
        job_id="job_double_gate",
        kind="provider_egress",
        objective="aprobar adjunto",
        input_query="analizar PDF",
        status=JobStatus.AWAITING_APPROVAL.value,
        requires_approval=True,
    )
    batch_digest = caller.stage_provider_egress_approval_from_job(job, provider_gate.value)
    job = ApprovalGate().approve(job)
    assert caller.approve_provider_egress_from_job(job, batch_digest=batch_digest)
    assert caller.grant_provider_egress_once_from_job(job)

    result = caller.call_model((message,), "cloud_fallback")
    assert result.response == "respuesta"
    assert caller.mark_provider_egress_consumed_from_job(job)
    assert [(method, path) for method, path, *_ in state.requests] == [("POST", "/v1/messages")]

    with pytest.raises(CloudFallbackApprovalRequired):
        caller.call_model((message,), "cloud_fallback")


def test_bound_attachment_metadata_is_revalidated_before_network(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"AAAA", media_type="application/pdf", display_name="source.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    attachment = _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.INLINE)
    approved = AttachmentBinding(content=attachment, metadata=port.metadata)
    port.data = b"BBBB"
    port.metadata = AttachmentDeliveryMetadata(
        sha256=hashlib.sha256(port.data).hexdigest(),
        size_bytes=len(port.data),
        media_type="application/pdf",
        display_name="source.pdf",
    )
    message = ModelMessage(role="user", content=(attachment,))

    with pytest.raises(NonFallbackProviderError, match="cambio"):
        _provider(base_url, attachment_port=port, egress_port=egress).generate(
            _request(
                messages=[message],
                permission_mode="automatic",
                attachment_bindings=(approved,),
            )
        )

    assert state.requests == []


def test_attachment_bytes_are_rehashed_before_network(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"AAAA", media_type="application/pdf", display_name="source.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    port.data = b"BBBB"
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )

    with pytest.raises(NonFallbackProviderError, match="sha256 o tamano"):
        _provider(base_url, attachment_port=port, egress_port=egress).generate(
            _request(messages=[message], permission_mode="automatic")
        )

    assert state.requests == []


@pytest.mark.parametrize("permission_mode", [PermissionMode.ASK, PermissionMode.ACCEPT_EDITS])
def test_files_requires_approval_before_any_request(monkeypatch, anthropic_server, permission_mode) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="source-name.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    with pytest.raises(EgressApprovalRequired):
        provider.generate(_request(messages=[message], permission_mode=permission_mode.value, operation_id="op-1"))
    assert state.requests == []


def test_approved_files_upload_message_and_cleanup(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="private-original.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    request = _request(messages=[message], permission_mode="ask", operation_id="op-1")
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    with pytest.raises(EgressApprovalRequired) as raised:
        provider.generate(request)
    egress.grant_once(raised.value.decision.request_id)
    response = provider.generate(request)

    assert response.content == "respuesta"
    assert [item[0:2] for item in state.requests] == [
        ("POST", "/v1/files"),
        ("POST", "/v1/messages"),
        ("DELETE", "/v1/files/file_test_1"),
    ]
    multipart = state.requests[0][3]
    assert b"private-original.pdf" not in multipart
    assert b"pdf" in multipart
    assert any(activity.event == "delete_confirmed" for activity in egress.activities())
    assert all(
        not activity.remote_file_hash or "file_test_1" not in activity.remote_file_hash
        for activity in egress.activities()
    )


def test_multifile_batch_approval_does_not_livelock(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(
            _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES, attachment_id="att-1"),
            _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES, attachment_id="att-2"),
        ),
    )
    request = _request(messages=[message], permission_mode="ask", operation_id="op-batch")
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)

    with pytest.raises(EgressApprovalRequired) as first:
        provider.generate(request)
    assert len(first.value.requests) == 2
    egress.grant_once(first.value.decisions[0].request_id)

    with pytest.raises(EgressApprovalRequired) as second:
        provider.generate(request)
    assert len(second.value.requests) == 1
    egress.grant_once(second.value.decisions[0].request_id)

    response = provider.generate(request)
    assert response.content == "respuesta"
    assert sum(method == "POST" and path == "/v1/files" for method, path, *_ in state.requests) == 2
    assert sum(method == "POST" and path == "/v1/messages" for method, path, *_ in state.requests) == 1


def test_automatic_upload_is_audited_without_popup(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None).generate(
        _request(messages=[message], permission_mode="automatic", operation_id="op-auto")
    )
    assert state.requests
    assert egress.activities()[0].event == "automatic_allowed"


@pytest.mark.parametrize("file_status", [404, 405, 501])
def test_files_unavailable_after_post_is_retention_unknown_and_terminal(
    monkeypatch,
    anthropic_server,
    file_status: int,
) -> None:
    base_url, state = anthropic_server
    state.file_status = file_status
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    with pytest.raises(NonFallbackProviderError, match="retencion remota desconocida"):
        _provider(base_url, attachment_port=port, egress_port=egress).generate(
            _request(messages=[message], permission_mode="automatic")
        )
    assert any(
        activity.event == "retention_unknown" and activity.detail == f"upload_http_{file_status}"
        for activity in egress.activities()
    )
    assert not any(method == "POST" and path == "/v1/messages" for method, path, *_ in state.requests)
    assert not any(method == "DELETE" for method, *_rest in state.requests)


def test_delete_retries_and_exhaustion_is_visible(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    state.delete_statuses = [500, 500, 500]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    with pytest.raises(NonFallbackProviderError, match="limpieza remota"):
        _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None).generate(
            _request(messages=[message], permission_mode="automatic")
        )
    assert sum(method == "DELETE" for method, *_rest in state.requests) == 3


def test_cancellation_after_upload_still_deletes_remote_file(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)

    def cancel_messages(*_args, **_kwargs):
        raise OperationCancelled

    monkeypatch.setattr(provider, "_post", cancel_messages)
    with pytest.raises(OperationCancelled):
        provider.generate(_request(messages=[message], permission_mode="automatic"))

    assert [(method, path) for method, path, *_rest in state.requests] == [
        ("POST", "/v1/files"),
        ("DELETE", "/v1/files/file_test_1"),
    ]


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_base_exception_after_upload_preserves_primary_and_cleans_remote_file(
    monkeypatch,
    anthropic_server,
    error_type: type[BaseException],
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    primary = error_type("PRIMARY")

    def fail_messages(*_args, **_kwargs):
        raise primary

    monkeypatch.setattr(provider, "_post", fail_messages)
    with pytest.raises(error_type) as raised:
        provider.generate(_request(messages=[message], permission_mode="automatic"))

    assert raised.value is primary
    assert [(method, path) for method, path, *_rest in state.requests] == [
        ("POST", "/v1/files"),
        ("DELETE", "/v1/files/file_test_1"),
    ]


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, GeneratorExit])
def test_cleanup_failure_does_not_replace_primary_base_exception(
    monkeypatch,
    anthropic_server,
    error_type: type[BaseException],
) -> None:
    base_url, state = anthropic_server
    state.delete_statuses = [500, 500, 500]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    primary = error_type("PRIMARY")

    def fail_messages(*_args, **_kwargs):
        raise primary

    monkeypatch.setattr(provider, "_post", fail_messages)
    with pytest.raises(error_type) as raised:
        provider.generate(_request(messages=[message], permission_mode="automatic"))

    assert raised.value is primary
    assert any("limpieza remota" in note for note in getattr(primary, "__notes__", ()))


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, GeneratorExit, SystemExit])
def test_multifile_cleanup_attempts_every_delete_and_preserves_turn_primary(
    monkeypatch,
    anthropic_server,
    error_type: type[BaseException],
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    primary = error_type("PRIMARY")
    cleanup_interruption = error_type("CLEANUP_SECRET_MUST_NOT_BE_RECORDED")
    delete_attempts: list[str] = []

    def interrupt_first_delete(upload):
        delete_attempts.append(upload.request.attachment_id)
        if len(delete_attempts) == 1:
            raise cleanup_interruption
        return ""

    def fail_messages(*_args, **_kwargs):
        raise primary

    monkeypatch.setattr(provider, "_delete_remote_file", interrupt_first_delete)
    monkeypatch.setattr(provider, "_post", fail_messages)

    with pytest.raises(error_type) as raised:
        provider.generate(
            _request(messages=[_two_file_message()], permission_mode="automatic", operation_id="op-cleanup-primary")
        )

    assert raised.value is primary
    assert delete_attempts == ["att-2", "att-1"]
    assert sum(method == "POST" and path == "/v1/files" for method, path, *_ in state.requests) == 2
    cleanup_activities = [activity for activity in egress.activities() if activity.event == "delete_failed"]
    expected_detail = {
        KeyboardInterrupt: "delete_keyboard_interrupt",
        GeneratorExit: "delete_generator_exit",
        SystemExit: "delete_system_exit",
    }[error_type]
    assert [activity.detail for activity in cleanup_activities] == [expected_detail]
    assert "CLEANUP_SECRET" not in repr(cleanup_activities)


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, GeneratorExit, SystemExit])
def test_multifile_cleanup_without_turn_primary_rethrows_first_interruption_after_full_batch(
    monkeypatch,
    anthropic_server,
    error_type: type[BaseException],
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    cleanup_interruption = error_type("CLEANUP_SECRET_MUST_NOT_BE_RECORDED")
    delete_attempts: list[str] = []

    def interrupt_first_delete(upload):
        delete_attempts.append(upload.request.attachment_id)
        if len(delete_attempts) == 1:
            raise cleanup_interruption
        return ""

    monkeypatch.setattr(provider, "_delete_remote_file", interrupt_first_delete)

    with pytest.raises(error_type) as raised:
        provider.generate(
            _request(messages=[_two_file_message()], permission_mode="automatic", operation_id="op-cleanup-only")
        )

    assert raised.value is cleanup_interruption
    assert delete_attempts == ["att-2", "att-1"]
    assert sum(method == "POST" and path == "/v1/files" for method, path, *_ in state.requests) == 2
    assert sum(method == "POST" and path == "/v1/messages" for method, path, *_ in state.requests) == 1
    cleanup_activities = [activity for activity in egress.activities() if activity.event == "delete_failed"]
    expected_detail = {
        KeyboardInterrupt: "delete_keyboard_interrupt",
        GeneratorExit: "delete_generator_exit",
        SystemExit: "delete_system_exit",
    }[error_type]
    assert [activity.detail for activity in cleanup_activities] == [expected_detail]
    assert "CLEANUP_SECRET" not in repr(cleanup_activities)


def test_multifile_cleanup_preserves_provider_error_identity_and_blocks_fallback(
    monkeypatch,
    anthropic_server,
) -> None:
    base_url, _state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)

    class HostileBlockProviderError(ProviderError):
        def block_fallback(self) -> None:
            raise SystemExit("BLOCK_SECRET")

    primary = HostileBlockProviderError("PRIMARY_SAFE")
    cleanup_interruption = KeyboardInterrupt("CLEANUP_SECRET_MUST_NOT_BE_RECORDED")
    delete_attempts: list[str] = []

    def interrupt_first_delete(upload):
        delete_attempts.append(upload.request.attachment_id)
        if len(delete_attempts) == 1:
            raise cleanup_interruption
        return ""

    def fail_messages(*_args, **_kwargs):
        raise primary

    monkeypatch.setattr(provider, "_delete_remote_file", interrupt_first_delete)
    monkeypatch.setattr(provider, "_post", fail_messages)

    with pytest.raises(ProviderError) as raised:
        provider.generate(
            _request(messages=[_two_file_message()], permission_mode="automatic", operation_id="op-provider-primary")
        )

    assert raised.value is primary
    assert primary.fallback_blocked is True
    assert delete_attempts == ["att-2", "att-1"]
    assert "CLEANUP_SECRET" not in " ".join(getattr(primary, "__notes__", ()))


def test_multifile_cleanup_types_audit_interruption_without_mislabeling_delete(
    monkeypatch,
    anthropic_server,
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    interruption = KeyboardInterrupt("AUDIT_SECRET_MUST_NOT_BE_RECORDED")
    raised_once = False

    def sink(activity) -> None:
        nonlocal raised_once
        if activity.event == "delete_confirmed" and not raised_once:
            raised_once = True
            raise interruption

    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(sink, cloud_policy=lambda _request: True)
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)

    with pytest.raises(KeyboardInterrupt) as raised:
        provider.generate(
            _request(
                messages=[_two_file_message()],
                permission_mode="automatic",
                operation_id="op-cleanup-audit",
            )
        )

    assert raised.value is interruption
    delete_paths = [path for method, path, *_rest in state.requests if method == "DELETE"]
    assert delete_paths == ["/v1/files/file_test_1", "/v1/files/file_test_1"]
    assert not any(
        activity.event == "delete_failed" and activity.detail.startswith("delete_") for activity in egress.activities()
    )
    assert "AUDIT_SECRET" not in repr(egress.activities())
    assert any("audit_interrupted" in note for note in getattr(interruption, "__notes__", ()))


def test_multifile_cleanup_preserves_delete_failure_when_delete_failed_audit_is_interrupted(
    monkeypatch,
    anthropic_server,
) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    state.delete_statuses = [400, 400]
    interruption = KeyboardInterrupt("AUDIT_SECRET_MUST_NOT_BE_RECORDED")

    def sink(activity) -> None:
        if activity.event == "delete_failed":
            raise interruption

    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(sink, cloud_policy=lambda _request: True)
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)

    with pytest.raises(KeyboardInterrupt) as raised:
        provider.generate(
            _request(
                messages=[_two_file_message()],
                permission_mode="automatic",
                operation_id="op-delete-and-audit-failure",
            )
        )

    assert raised.value is interruption
    assert sum(method == "DELETE" for method, *_rest in state.requests) == 2
    notes = " ".join(getattr(interruption, "__notes__", ()))
    assert "delete_not_confirmed" in notes
    assert "audit_interrupted" in notes
    assert "AUDIT_SECRET" not in notes


def test_delete_responses_are_closed_across_retry(monkeypatch, anthropic_server) -> None:
    base_url, _state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    first = requests.Response()
    first.status_code = 500
    first.headers["retry-after"] = "0"
    second = requests.Response()
    second.status_code = 200
    second._content = b'{"type":"file_deleted","id":"file_test_1"}'
    closed: list[requests.Response] = []
    first.close = lambda: closed.append(first)  # type: ignore[method-assign]
    second.close = lambda: closed.append(second)  # type: ignore[method-assign]
    monkeypatch.setattr(requests, "delete", lambda *_args, **_kwargs: first if not closed else second)

    _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None).generate(
        _request(messages=[message], permission_mode="automatic")
    )

    assert closed == [first, second]


def test_stream_http_error_closes_response(monkeypatch, anthropic_server) -> None:
    base_url, _state = anthropic_server
    response = requests.Response()
    response.status_code = 400
    response._content = b'{"error":{"type":"invalid_request_error"}}'
    closed: list[bool] = []
    response.close = lambda: closed.append(True)  # type: ignore[method-assign]

    with pytest.raises(ProviderError, match="HTTP 400"):
        _provider(base_url)._consume_stream(response, lambda _chunk: None)

    assert closed == [True]


def test_pre_cancelled_request_never_contacts_provider(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    cancel_event = threading.Event()
    with cancellation_scope(cancel_event):
        cancel_event.set()
        with pytest.raises(OperationCancelled):
            _provider(base_url).generate(_request())
    assert state.requests == []


def test_cancellation_between_file_uploads_stops_batch_and_cleans_first(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _MultiAttachmentPort({"att-1": b"one", "att-2": b"two"})
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(
            _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES, attachment_id="att-1"),
            _attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES, attachment_id="att-2"),
        ),
    )
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    cancel_event = threading.Event()
    real_post = requests.post

    def cancel_after_first_upload(url, *args, **kwargs):
        response = real_post(url, *args, **kwargs)
        if str(url).endswith("/v1/files"):
            cancel_event.set()
        return response

    monkeypatch.setattr(requests, "post", cancel_after_first_upload)
    with cancellation_scope(cancel_event):
        with pytest.raises(OperationCancelled):
            provider.generate(_request(messages=[message], permission_mode="automatic"))
    assert [(method, path) for method, path, *_rest in state.requests] == [
        ("POST", "/v1/files"),
        ("DELETE", "/v1/files/file_test_1"),
    ]


def test_cancellation_after_messages_response_cleans_upload(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    provider = _provider(base_url, attachment_port=port, egress_port=egress, sleep=lambda _delay: None)
    cancel_event = threading.Event()
    real_post = requests.post

    def cancel_after_messages(url, *args, **kwargs):
        response = real_post(url, *args, **kwargs)
        if str(url).endswith("/v1/messages"):
            cancel_event.set()
        return response

    monkeypatch.setattr(requests, "post", cancel_after_messages)
    with cancellation_scope(cancel_event):
        with pytest.raises(OperationCancelled):
            provider.generate(_request(messages=[message], permission_mode="automatic"))
    assert [(method, path) for method, path, *_rest in state.requests] == [
        ("POST", "/v1/files"),
        ("POST", "/v1/messages"),
        ("DELETE", "/v1/files/file_test_1"),
    ]


@pytest.mark.parametrize(
    ("file_status", "response_mode", "detail"),
    [
        (500, "ok", "upload_http_500"),
        (200, "invalid_json", "upload_invalid_json"),
        (200, "missing_id", "upload_missing_file_id"),
    ],
)
def test_ambiguous_upload_records_retention_unknown(
    monkeypatch,
    anthropic_server,
    file_status: int,
    response_mode: str,
    detail: str,
) -> None:
    base_url, state = anthropic_server
    state.file_status = file_status
    state.file_response_mode = response_mode
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-123456789")
    port = _AttachmentPort(b"pdf", media_type="application/pdf", display_name="safe.pdf")
    egress = PermissionModeEgressDecisionPort(cloud_policy=lambda _request: True)
    message = ModelMessage(
        role="user",
        content=(_attachment(ModelContentKind.PDF, delivery=AttachmentDelivery.FILES),),
    )
    with pytest.raises(NonFallbackProviderError, match="retencion remota"):
        _provider(base_url, attachment_port=port, egress_port=egress).generate(
            _request(messages=[message], permission_mode="automatic")
        )
    assert any(activity.event == "retention_unknown" and activity.detail == detail for activity in egress.activities())
    assert not any(method == "POST" and path == "/v1/messages" for method, path, *_ in state.requests)


def test_remote_error_never_echoes_secret(monkeypatch, anthropic_server) -> None:
    base_url, state = anthropic_server
    secret = "sk-ant-reflected-secret-123456789"
    state.message_status = 400
    state.reflected_secret = secret
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    with pytest.raises(ProviderError) as raised:
        _provider(base_url).generate(_request())
    assert secret not in str(raised.value)
    assert "invalid_request_error" in str(raised.value)
