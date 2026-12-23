"""Cableado de provider_attachments: el engine entrega adjuntos al proveedor via el puerto F3 y el gate de egress."""

from __future__ import annotations

from pathlib import Path

import pytest

from nexo.app_factory import create_engine_for_conversation
from nexo.config import Settings
from nexo.conversation_attachments import AttachmentError, AttachmentSource, ConversationAttachmentStore
from nexo.conversation_scope import ConversationScopeStore
from nexo.core import ChatbotEngine
from nexo.llm_providers.anthropic_provider import AnthropicProvider
from nexo.llm_providers.base import (
    AttachmentContent,
    AttachmentDeliveryStream,
    ModelContentKind,
    ModelMessage,
    ModelRequest,
    NonFallbackProviderError,
)
from nexo.models import ModelProfile, ModelRegistry
from nexo.provider_attachments import ConversationAttachmentDeliveryAdapter


def _engine(tmp_path: Path):
    scope_store = ConversationScopeStore(tmp_path / "nexo-data")
    scope = scope_store.create("entrega")
    settings = Settings(workspace_path=tmp_path)
    engine = create_engine_for_conversation(ChatbotEngine, settings, scope, scope_store, resume_jobs=False)
    store = ConversationAttachmentStore(scope_store.conversation_dir(scope.conversation_id), scope.conversation_id)
    source = tmp_path / "informe.pdf"
    source.write_bytes(b"%PDF-1.4 contenido")
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="application/pdf")
    return engine, scope, ref


def test_engine_model_caller_resolves_real_attachments_through_the_delivery_port(tmp_path: Path) -> None:
    engine, scope, ref = _engine(tmp_path)
    port = engine.model_caller.attachment_port
    assert isinstance(port, ConversationAttachmentDeliveryAdapter)

    message = ModelMessage(
        role="user",
        content=(
            AttachmentContent(
                attachment_id=ref.attachment_id,
                conversation_id=scope.conversation_id,
                media_type="application/pdf",
                display_name="informe.pdf",
                kind=ModelContentKind.PDF,
            ),
        ),
    )
    (binding,) = engine.model_caller._snapshot_attachment_bindings((message,))
    assert binding.metadata.sha256 == ref.sha256
    assert binding.metadata.size_bytes == ref.size_bytes
    with port.open_stream(
        attachment_id=ref.attachment_id, conversation_id=scope.conversation_id, expected=binding.metadata
    ) as delivery:
        assert isinstance(delivery, AttachmentDeliveryStream)
        assert delivery.stream.read() == b"%PDF-1.4 contenido"


def test_delivery_port_rejects_other_conversation_and_unknown_attachment(tmp_path: Path) -> None:
    engine, scope, ref = _engine(tmp_path)
    port = engine.model_caller.attachment_port
    assert port is not None
    other = ConversationScopeStore(tmp_path / "nexo-data").create("otra")
    with pytest.raises(AttachmentError):
        port.describe(attachment_id=ref.attachment_id, conversation_id=other.conversation_id)
    with pytest.raises(AttachmentError):
        port.describe(attachment_id="att_" + "0" * 64, conversation_id=scope.conversation_id)


def test_reloaded_cloud_provider_gets_the_port_but_stays_blocked_without_egress_opt_in(tmp_path: Path) -> None:
    engine, scope, ref = _engine(tmp_path)
    registry = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="fake"),
        local_fast=ModelProfile(provider="ollama", model="fake"),
        cloud_fallback=ModelProfile(provider="anthropic", model="claude-test", api_key_env="NEXO_TEST_KEY"),
    )
    engine.model_caller.reload_registry(registry)

    providers = [p for p in engine.model_caller.providers.providers.values() if isinstance(p, AnthropicProvider)]
    assert providers, "la recarga debe construir el proveedor Anthropic"
    for provider in providers:
        assert isinstance(provider.attachment_port, ConversationAttachmentDeliveryAdapter)
        assert provider.egress_port is None  # sin EgressDecisionPort conectado no hay subida cloud
    assert engine.model_caller.egress_port is None
    message = ModelMessage(
        role="user",
        content=(
            AttachmentContent(
                attachment_id=ref.attachment_id,
                conversation_id=scope.conversation_id,
                media_type="application/pdf",
                display_name="informe.pdf",
                kind=ModelContentKind.PDF,
            ),
        ),
    )
    request = ModelRequest(alias="cloud_fallback", model="claude-test", messages=(message,))
    with pytest.raises(NonFallbackProviderError, match="EgressDecisionPort"):
        providers[0]._preflight_attachments((message,), request)
