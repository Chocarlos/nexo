"""Turn-level attachment contracts: typed context, budgets and safe prompt projection."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import pytest

from nexo.activity import ActivityLogger
from nexo.attachment_turn_context import (
    ATTACHMENT_ONLY_INSTRUCTION,
    AttachmentTurnContextBuilder,
    AttachmentTurnContextSnapshot,
    render_attachment_bundle,
)
from nexo.config import Settings
from nexo.context_items import ContextKind, ExtractionStatus, RedactionStatus
from nexo.contracts import ReasoningEffort, StrategyDecision
from nexo.conversation_attachments import (
    AttachmentOwnershipError,
    AttachmentSource,
    ConversationAttachmentStore,
)
from nexo.core import ChatbotEngine
from nexo.file_extraction import FileExtractionResult
from nexo.llm_providers.base import ModelProvider, ModelRequest, ModelResponse
from nexo.llm_providers.factory import ProviderRegistry
from nexo.memory import ConversationMemory
from nexo.model_caller import ModelCaller
from nexo.models import ModelProfile, ModelRegistry
from nexo.response_cycle import ResponseCycleResult
from nexo.router import RouteDecision
from nexo.turn_context_flow import TurnContextFlowMixin
from nexo.validator import ValidationResult

FAKE_TOKEN = "ghp_abc123ABC456def789GHI012jkl345MNO6"


def _store(tmp_path: Path, conversation_id: str = "conversation-a") -> ConversationAttachmentStore:
    return ConversationAttachmentStore(tmp_path / conversation_id, conversation_id)


def _stage(
    store: ConversationAttachmentStore,
    tmp_path: Path,
    name: str,
    payload: bytes,
    *,
    mime_type: str | None = None,
):
    source = tmp_path / "picker-source" / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(payload)
    return source, store.stage(
        source,
        source=AttachmentSource.PICKER,
        mime_type=mime_type,
    )


class _FakeExtractionRegistry:
    def __init__(self, results: dict[str, FileExtractionResult]) -> None:
        self.results = results
        self.calls: list[dict[str, object]] = []

    def extract_stream(self, stream, **kwargs) -> FileExtractionResult:
        self.calls.append(dict(kwargs))
        assert stream.read(1), "the builder must open the private blob, not an empty/path-only surrogate"
        return self.results[str(kwargs["display_name"])]


class _ExplodingExtractionRegistry:
    def extract_stream(self, stream, **kwargs) -> FileExtractionResult:  # pragma: no cover - must not run
        del stream, kwargs
        raise AssertionError("ownership must be rejected before extraction")


def test_builder_creates_redacted_bundle_without_paths_or_raw_secret(tmp_path: Path) -> None:
    store = _store(tmp_path)
    source, ref = _stage(
        store,
        tmp_path,
        "notes.txt",
        f"hallazgo publico\ntoken={FAKE_TOKEN}\n".encode(),
        mime_type="text/plain",
    )

    context = AttachmentTurnContextBuilder(store, max_tokens=128, max_preview_chars=256).build(
        conversation_id="conversation-a",
        attachment_ids=[ref.attachment_id],
        user_input="resume el adjunto",
    )

    assert context.history_user_input == "resume el adjunto"
    assert context.processing_input == "resume el adjunto"
    assert context.context_bundle.metadata == {
        "conversation_id": "conversation-a",
        "attachment_ids": [ref.attachment_id],
        "source": "conversation_attachments",
    }
    assert len(context.context_bundle.items) == 1
    item = context.context_bundle.items[0]
    assert item.kind == ContextKind.FILE.value
    assert item.path == item.uri == item.content_ref == ""
    assert item.provenance == {
        "resolver": "conversation_attachment",
        "attachment_id": ref.attachment_id,
    }
    assert item.redaction_status == RedactionStatus.REDACTED.value
    assert "hallazgo publico" in item.sanitized_preview
    assert "[REDACTED" in item.sanitized_preview

    rendered = render_attachment_bundle(context.context_bundle, max_chars=2_000)
    serialized = repr(context.context_bundle.to_dict()) + rendered
    assert FAKE_TOKEN not in serialized
    assert str(source) not in serialized
    assert str(tmp_path) not in serialized


@pytest.mark.parametrize("user_input", ["resume el adjunto", ""])
def test_attachment_turn_snapshot_is_strict_redacted_and_restorable_for_root_retry(
    tmp_path: Path,
    user_input: str,
) -> None:
    store = _store(tmp_path)
    source, ref = _stage(
        store,
        tmp_path,
        "retry.txt",
        f"evidencia estable token={FAKE_TOKEN}".encode(),
        mime_type="text/plain",
    )
    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a",
        attachment_ids=[ref.attachment_id],
        user_input=user_input,
    )

    payload = context.to_snapshot().to_dict()
    serialized = repr(payload)
    assert FAKE_TOKEN not in serialized
    assert str(source) not in serialized
    assert str(tmp_path) not in serialized
    loaded = AttachmentTurnContextSnapshot.from_dict(payload)
    restored = loaded.restore(user_input=context.processing_input)

    assert restored.attachment_ids == context.attachment_ids
    assert restored.attachment_refs == context.attachment_refs
    assert restored.context_bundle.to_dict() == context.context_bundle.to_dict()
    assert restored.max_render_chars == context.max_render_chars
    assert restored.history_user_input == context.history_user_input
    assert restored.processing_input == context.processing_input

    with_extra = copy.deepcopy(payload)
    with_extra["unexpected"] = True
    with pytest.raises(ValueError, match="faltantes o inesperados"):
        AttachmentTurnContextSnapshot.from_dict(with_extra)

    with_path = copy.deepcopy(payload)
    with_path["context_bundle"]["items"][0]["path"] = str(source)
    with pytest.raises(ValueError, match="rutas"):
        AttachmentTurnContextSnapshot.from_dict(with_path)

    with_metadata_path = copy.deepcopy(payload)
    with_metadata_path["context_bundle"]["items"][0]["metadata"]["source_path"] = str(source)
    with pytest.raises(ValueError, match="metadata de ruta"):
        AttachmentTurnContextSnapshot.from_dict(with_metadata_path)

    with_forged_provenance = copy.deepcopy(payload)
    with_forged_provenance["context_bundle"]["items"][0]["provenance"]["resolver"] = "free_path"
    with pytest.raises(ValueError, match="Provenance"):
        AttachmentTurnContextSnapshot.from_dict(with_forged_provenance)

    for field, forged_value in (
        ("kind", 7),
        ("token_estimate", "1"),
        ("token_estimate", True),
        ("token_estimate", 1.0),
    ):
        with_coercion = copy.deepcopy(payload)
        with_coercion["context_bundle"]["items"][0][field] = forged_value
        with pytest.raises(ValueError, match="coerciones"):
            AttachmentTurnContextSnapshot.from_dict(with_coercion)

    with_defaulted_bundle_id = copy.deepcopy(payload)
    with_defaulted_bundle_id["context_bundle"]["bundle_id"] = ""
    with pytest.raises(ValueError, match="coerciones"):
        AttachmentTurnContextSnapshot.from_dict(with_defaulted_bundle_id)

    with_neutral_path_key = copy.deepcopy(payload)
    with_neutral_path_key["context_bundle"]["items"][0]["metadata"]["location"] = str(source)
    with pytest.raises(ValueError, match="metadata no autorizada"):
        AttachmentTurnContextSnapshot.from_dict(with_neutral_path_key)

    with_embedded_path = copy.deepcopy(payload)
    with_embedded_path["context_bundle"]["items"][0]["metadata"]["degraded_reason"] = f"fallo en {source}"
    with pytest.raises(ValueError, match="metadata de ruta"):
        AttachmentTurnContextSnapshot.from_dict(with_embedded_path)

    with_short_posix_path = copy.deepcopy(payload)
    with_short_posix_path["context_bundle"]["items"][0]["metadata"]["degraded_reason"] = "fallo en /tmp"
    with pytest.raises(ValueError, match="metadata de ruta"):
        AttachmentTurnContextSnapshot.from_dict(with_short_posix_path)


@pytest.mark.parametrize(
    "path_value",
    [
        "file:C:/Users/ExampleUser/secret",
        "file:%2F%2Fserver%2Fshare",
        "C:%5CUsers%5CExampleUser",
        "FILE:C:\\USERS\\EXAMPLEUSER",
        "C%3A%5CUsers%5CExampleUser",
        "%5C%5Cserver%5Cshare",
        "%2Fetc%2Fpasswd",
        "fi\x00le:C:/Users/ExampleUser",
        "fi\u200ble:C:/Users/ExampleUser",
        "fi\u202ele:C:/Users/ExampleUser",
        "error:C:/Users/ExampleUser",
        "error:/etc/passwd",
        "file\uff1aC:/Users/ExampleUser",
        "fi\u217ce:C:/Users/ExampleUser",
        "f%69le:C:/Users/ExampleUser",
        "%43%3A%5CUsers%5CExampleUser",
        "/",
        ".C:/",
        "error.C:/",
        ".C:\\",
        "error.C:\\",
        "%63%3A%5C",
        "%63%3A%2F",
        "%46%49%4C%45:relative.txt",
        "file%253A%252F%252Fserver%252Fshare",
        "%2543%253A%255CUsers%255CExampleUser",
        "safe%2500suffix",
    ],
)
def test_attachment_turn_snapshot_rejects_obfuscated_local_paths(tmp_path: Path, path_value: str) -> None:
    store = _store(tmp_path)
    _source, ref = _stage(store, tmp_path, "path-probe.txt", b"safe", mime_type="text/plain")
    payload = (
        AttachmentTurnContextBuilder(store)
        .build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="probe")
        .to_snapshot()
        .to_dict()
    )
    payload["context_bundle"]["items"][0]["metadata"]["degraded_reason"] = path_value

    with pytest.raises(ValueError, match="metadata de ruta"):
        AttachmentTurnContextSnapshot.from_dict(payload)


@pytest.mark.parametrize(
    "safe_value",
    [
        "docs/file.txt",
        "../notes/result.txt",
        "error: docs/file.txt",
        "https://example.com/a/b",
        "HTTP://example.com/x",
        "https://example.com/%2Fetc%2Fpasswd",
    ],
)
def test_attachment_turn_snapshot_allows_relative_and_http_metadata(tmp_path: Path, safe_value: str) -> None:
    store = _store(tmp_path)
    _source, ref = _stage(store, tmp_path, "safe-path.txt", b"safe", mime_type="text/plain")
    payload = (
        AttachmentTurnContextBuilder(store)
        .build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="probe")
        .to_snapshot()
        .to_dict()
    )
    payload["context_bundle"]["items"][0]["metadata"]["degraded_reason"] = safe_value

    assert AttachmentTurnContextSnapshot.from_dict(payload).to_dict() == payload


@pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
def test_attachment_turn_snapshot_rejects_all_non_finite_json_floats(
    tmp_path: Path,
    non_finite: float,
) -> None:
    store = _store(tmp_path)
    _source, ref = _stage(store, tmp_path, "float-probe.txt", b"safe", mime_type="text/plain")
    payload = (
        AttachmentTurnContextBuilder(store)
        .build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="probe")
        .to_snapshot()
        .to_dict()
    )
    payload["context_bundle"]["items"][0]["metadata"]["extraction"]["width"] = non_finite

    with pytest.raises(ValueError, match="float JSON no finito"):
        AttachmentTurnContextSnapshot.from_dict(payload)


def test_attachment_turn_snapshot_allows_finite_float_metadata(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _source, ref = _stage(store, tmp_path, "finite-float.txt", b"safe", mime_type="text/plain")
    payload = (
        AttachmentTurnContextBuilder(store)
        .build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="probe")
        .to_snapshot()
        .to_dict()
    )
    payload["context_bundle"]["items"][0]["metadata"]["extraction"]["width"] = 1.5

    assert AttachmentTurnContextSnapshot.from_dict(payload).to_dict() == payload


@pytest.mark.parametrize(
    "preview",
    [
        "hallazgo en C:/Users/ExampleUser/secret.txt",
        "fallo en %252Fetc%252Fpasswd",
        "texto%2500oculto",
        "texto\u200boculto",
    ],
)
def test_attachment_turn_snapshot_rejects_paths_and_controls_in_sanitized_preview(
    tmp_path: Path,
    preview: str,
) -> None:
    store = _store(tmp_path)
    _source, ref = _stage(store, tmp_path, "preview-probe.txt", b"safe", mime_type="text/plain")
    payload = (
        AttachmentTurnContextBuilder(store)
        .build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="probe")
        .to_snapshot()
        .to_dict()
    )
    payload["context_bundle"]["items"][0]["sanitized_preview"] = preview

    with pytest.raises(ValueError, match="sanitized_preview"):
        AttachmentTurnContextSnapshot.from_dict(payload)


@pytest.mark.parametrize("encoding_depth", [8, 40])
def test_attachment_turn_snapshot_rejects_deeply_nested_percent_encoded_paths(
    tmp_path: Path,
    encoding_depth: int,
) -> None:
    store = _store(tmp_path)
    _source, ref = _stage(store, tmp_path, "nested-path.txt", b"safe", mime_type="text/plain")
    payload = (
        AttachmentTurnContextBuilder(store)
        .build(conversation_id="conversation-a", attachment_ids=[ref.attachment_id], user_input="probe")
        .to_snapshot()
        .to_dict()
    )
    nested = "file:///etc/passwd"
    for _ in range(encoding_depth):
        nested = quote(nested, safe="")
    payload["context_bundle"]["items"][0]["metadata"]["degraded_reason"] = nested

    with pytest.raises(ValueError, match="metadata de ruta"):
        AttachmentTurnContextSnapshot.from_dict(payload)


def test_unknown_format_degrades_explicitly_to_metadata(tmp_path: Path) -> None:
    store = _store(tmp_path)
    source, ref = _stage(
        store,
        tmp_path,
        "opaque.xyzq",
        b"opaque payload that must not be described as understood",
        mime_type="application/octet-stream",
    )

    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a",
        attachment_ids=[ref.attachment_id],
        user_input="inspecciona",
    )

    item = context.context_bundle.items[0]
    assert item.extraction_status == ExtractionStatus.UNSUPPORTED.value
    assert item.metadata["extractor"] == "metadata"
    assert item.metadata["degraded"] is True
    assert "No hay extractor" in item.sanitized_preview
    assert "Degradacion explicita" in item.sanitized_preview
    assert str(source) not in item.sanitized_preview


@pytest.mark.parametrize(
    ("name", "mime_type", "kind", "extractor", "text"),
    [
        ("scan.png", "image/png", ContextKind.IMAGE.value, "image_metadata", "width: 12\nheight: 8"),
        ("brief.pdf", "application/pdf", ContextKind.PDF.value, "pdf", "texto PDF local"),
        (
            "notes.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ContextKind.FILE.value,
            "word",
            "texto Word local",
        ),
        (
            "table.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ContextKind.FILE.value,
            "excel",
            "celda local",
        ),
        (
            "deck.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ContextKind.FILE.value,
            "powerpoint",
            "diapositiva local",
        ),
    ],
)
def test_optional_multimodal_extractors_feed_only_bounded_safe_results(
    tmp_path: Path,
    name: str,
    mime_type: str,
    kind: str,
    extractor: str,
    text: str,
) -> None:
    store = _store(tmp_path)
    source, ref = _stage(store, tmp_path, name, b"private container bytes", mime_type=mime_type)
    result = FileExtractionResult(
        path=source,
        text=text,
        extractor=extractor,
        mime_type=mime_type,
        metadata={"width": 12, "height": 8, "original_path": str(source)},
        extraction_status=ExtractionStatus.EXTRACTED.value,
        warnings=("extraccion local acotada",),
    )
    registry = _FakeExtractionRegistry({name: result})

    context = AttachmentTurnContextBuilder(
        store,
        extraction_registry=registry,
        max_tokens=32,
        max_preview_chars=64,
    ).build(
        conversation_id="conversation-a",
        attachment_ids=[ref.attachment_id],
        user_input="analiza",
    )

    item = context.context_bundle.items[0]
    assert item.kind == kind
    assert item.metadata["extractor"] == extractor
    assert "original_path" not in item.metadata["extraction"]
    assert item.path == item.uri == ""
    assert item.token_estimate <= 32
    assert str(source) not in repr(item.to_dict())
    assert registry.calls[0]["size_bytes"] == len(b"private container bytes")


def test_multiple_attachment_only_turn_uses_ephemeral_neutral_instruction(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _, first = _stage(store, tmp_path, "first.txt", b"uno", mime_type="text/plain")
    _, second = _stage(store, tmp_path, "second.txt", b"dos", mime_type="text/plain")

    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a",
        attachment_ids=[first.attachment_id, second.attachment_id, first.attachment_id],
        user_input="   ",
    )

    assert context.history_user_input == ""
    assert context.processing_input == ATTACHMENT_ONLY_INSTRUCTION
    assert context.attachment_ids == (first.attachment_id, second.attachment_id)
    assert [item.metadata["attachment_id"] for item in context.context_bundle.items] == [
        first.attachment_id,
        second.attachment_id,
    ]

    memory = ConversationMemory(max_messages=10, summary_max_chars=1_000)
    memory.add("user", context.history_user_input, attachment_refs=context.attachment_refs)
    memory.add("assistant", "hallazgos")
    snapshot, _ = memory.snapshot()
    provider_messages = memory.build_messages("sistema")

    assert snapshot[0]["content"] == ""
    assert ATTACHMENT_ONLY_INSTRUCTION not in repr(snapshot)
    assert snapshot[0]["attachment_refs"] == [ref.to_dict() for ref in context.attachment_refs]
    assert all(set(message) == {"role", "content"} for message in provider_messages)
    assert ATTACHMENT_ONLY_INSTRUCTION not in repr(provider_messages)
    assert "uno" not in repr(provider_messages)
    assert "dos" not in repr(provider_messages)
    assert [item.sanitized_preview for item in context.context_bundle.items] == ["uno", "dos"]


def test_attachment_bundle_render_is_explicit_and_never_implicit_active_context(tmp_path: Path) -> None:
    store = _store(tmp_path)
    source, ref = _stage(store, tmp_path, "safe.txt", b"evidencia", mime_type="text/plain")
    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a",
        attachment_ids=[ref.attachment_id],
        user_input="analiza",
    )

    merged = TurnContextFlowMixin._merge_active_contexts("base", "retrieval")
    explicit_fallback = render_attachment_bundle(context.context_bundle, max_chars=context.max_render_chars)

    assert merged == "base\n\nretrieval"
    assert "evidencia" not in merged
    assert "evidencia" in explicit_fallback
    assert str(source) not in explicit_fallback
    assert str(tmp_path) not in explicit_fallback


def test_cross_conversation_ownership_is_rejected_before_extraction(tmp_path: Path) -> None:
    store = _store(tmp_path, "conversation-a")
    _, ref = _stage(store, tmp_path, "owned.txt", b"private", mime_type="text/plain")
    builder = AttachmentTurnContextBuilder(store, extraction_registry=_ExplodingExtractionRegistry())

    with pytest.raises(AttachmentOwnershipError):
        builder.build(
            conversation_id="conversation-b",
            attachment_ids=[ref.attachment_id],
            user_input="analiza",
        )


def test_engine_process_carries_ids_to_structured_context_and_blank_history(tmp_path: Path) -> None:
    conversation_id = "conversation-engine"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=conversation_id,
        data_root=tmp_path / "nexo-data",
        resume_jobs=False,
    )
    assert engine.conversation_scope_store is not None
    store = ConversationAttachmentStore(
        engine.conversation_scope_store.conversation_dir(conversation_id),
        conversation_id,
    )
    first_source = tmp_path / "engine-first.txt"
    second_source = tmp_path / "engine-second.txt"
    first_source.write_text("hallazgo uno", encoding="utf-8")
    second_source.write_text("hallazgo dos", encoding="utf-8")
    first = store.stage(first_source, source=AttachmentSource.PICKER)
    second = store.stage(second_source, source=AttachmentSource.DROP)
    route = RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response="esta regla debe ceder ante los adjuntos",
        reason="respuesta_por_regla",
        reasoning_effort=ReasoningEffort.NONE,
    )
    cycle_result = ResponseCycleResult(
        response="hallazgos procesados",
        prompt_tokens=17,
        nodes=("router", "call_model"),
        validation=ValidationResult(status="PASS"),
        pending_patch=None,
        pipeline_run=None,
        last_task_state=None,
        last_model_alias_used="local_fast",
        model_notice="",
    )
    captured: dict[str, object] = {}

    def fake_cycle(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return cycle_result

    with (
        patch("nexo.core.TaskRouter.route", return_value=route),
        patch.object(engine.response_cycle, "build_retrieval_context", return_value=None),
        patch.object(engine.response_cycle, "run", side_effect=fake_cycle),
    ):
        response = engine.process(
            "   ",
            attachment_ids=(first.attachment_id, second.attachment_id),
        )

    assert response == "hallazgos procesados"
    args = captured["args"]
    kwargs = captured["kwargs"]
    assert isinstance(args, tuple)
    assert isinstance(kwargs, dict)
    assert args[0] == ATTACHMENT_ONLY_INSTRUCTION
    assert args[3].deterministic_response is None
    assert kwargs["active_context"] == engine.active_context
    attachment_context = kwargs["attachment_context"]
    assert [item.metadata["attachment_id"] for item in attachment_context.context_bundle.items] == [
        first.attachment_id,
        second.attachment_id,
    ]
    assert str(first_source) not in repr(attachment_context.context_bundle.to_dict())
    assert str(second_source) not in repr(attachment_context.context_bundle.to_dict())

    messages, _summary = engine.memory.snapshot()
    user_message = [message for message in messages if message["role"] == "user"][-1]
    assert user_message["content"] == ""
    assert [ref["attachment_id"] for ref in user_message["attachment_refs"]] == [
        first.attachment_id,
        second.attachment_id,
    ]
    assert ATTACHMENT_ONLY_INSTRUCTION not in repr(messages)


def test_response_cycle_propagates_typed_attachment_context_to_model_call_boundary(tmp_path: Path) -> None:
    conversation_id = "conversation-model-boundary"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=conversation_id,
        data_root=tmp_path / "nexo-data",
        resume_jobs=False,
    )
    assert engine.conversation_scope_store is not None
    store = ConversationAttachmentStore(
        engine.conversation_scope_store.conversation_dir(conversation_id),
        conversation_id,
    )
    source = tmp_path / "native-image.png"
    source.write_bytes(b"not-a-real-image-but-private")
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="image/png")
    attachment_context = AttachmentTurnContextBuilder(store).build(
        conversation_id=conversation_id,
        attachment_ids=[ref.attachment_id],
        user_input="analiza",
    )
    route = RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response=None,
        reason="attachment_turn",
        reasoning_effort=ReasoningEffort.NONE,
    )
    strategy = StrategyDecision(
        expand_dependencies_immediately=False,
        load_related_tests=False,
        preferred_model_alias="local_fast",
        max_loop_iterations=1,
        response_style="directo",
        risk_paths=(),
        reasoning_effort=ReasoningEffort.NONE,
    )
    captured: dict[str, object] = {}

    def fake_model_call(messages, alias, **kwargs):
        captured["messages"] = messages
        captured["alias"] = alias
        captured["attachment_context"] = kwargs.get("attachment_context")
        return SimpleNamespace(
            response="modelo recibio contexto tipado",
            used_alias=alias,
            prompt_prefix_hash="",
            prompt_prefix_stable=False,
            notice="",
        )

    prepared_messages = [
        {"role": "system", "content": "sistema"},
        {"role": "user", "content": "analiza"},
    ]
    with (
        patch.object(
            engine.response_cycle,
            "_prepare_messages_for_alias",
            return_value=(prepared_messages, 2, 100, 0, 100),
        ),
        patch.object(engine.model_caller, "call_model", side_effect=fake_model_call),
    ):
        response, *_budgets = engine.response_cycle._generate_initial_response(
            strategy_decision=strategy,
            user_input="analiza",
            agent_query="analiza",
            effective_mode="programacion",
            route=route,
            context_text="",
            nodes=[],
            progress_callback=None,
            stream_callback=None,
            attachment_context=attachment_context,
        )

    assert response == "modelo recibio contexto tipado"
    assert captured["messages"] == prepared_messages
    assert captured["alias"] == "local_fast"
    received = captured["attachment_context"]
    assert received is attachment_context
    assert received.attachment_ids == (ref.attachment_id,)
    assert received.attachment_refs == (attachment_context.attachment_refs[0],)
    assert received.context_bundle is attachment_context.context_bundle
    assert str(source) not in repr(received.context_bundle.to_dict())


@pytest.mark.parametrize("native_capability", [False, True])
def test_model_caller_uses_capability_to_choose_explicit_text_or_typed_context(
    tmp_path: Path,
    native_capability: bool,
) -> None:
    store = _store(tmp_path)
    source, ref = _stage(store, tmp_path, "provider-image.png", b"private-image", mime_type="image/png")
    attachment_context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conversation-a",
        attachment_ids=[ref.attachment_id],
        user_input="analiza",
    )
    requests: list[ModelRequest] = []

    class CapturingProvider(ModelProvider):
        name = "capture"

        def healthcheck(self, *, force: bool = False):
            raise AssertionError("healthcheck no debe ser necesario para un alias resuelto")

        def supports_attachment_context(self) -> bool:
            return native_capability

        def generate(self, request: ModelRequest) -> ModelResponse:
            requests.append(request)
            return ModelResponse(
                provider="ollama",
                alias="local_fast",
                model="fake",
                content="ok",
            )

    settings = Settings(workspace_path=tmp_path)
    registry = ModelRegistry(
        local_default=ModelProfile(provider="ollama", model="fake"),
        local_fast=ModelProfile(provider="ollama", model="fake"),
        cloud_fallback=ModelProfile(provider="none", model=""),
    )
    provider = CapturingProvider()
    providers = ProviderRegistry(
        model_registry=registry,
        providers={"local_fast": provider},
        settings=settings,
    )
    caller = ModelCaller(
        client=MagicMock(),
        settings=settings,
        model_registry=registry,
        activity_logger=ActivityLogger(tmp_path / "activity.log"),
        providers=providers,
    )
    messages = [
        {"role": "system", "content": "sistema"},
        {"role": "user", "content": "analiza"},
    ]
    decision = SimpleNamespace(mode="auto")
    with (
        patch.object(caller, "model_candidates", return_value=[("local_fast", registry.local_fast)]),
        patch.object(caller.selection_policy, "choose", return_value=decision),
    ):
        result = caller.call_model(messages, "local_fast", attachment_context=attachment_context)

    assert result.response == "ok"
    assert len(requests) == 1
    request = requests[0]
    fallbacks = [
        message
        for message in request.messages
        if isinstance(message.content, str) and message.content.startswith("Fallback textual de adjuntos")
    ]
    if native_capability:
        assert request.attachment_context is attachment_context
        assert [(message.role, message.content) for message in request.messages] == [
            ("system", "sistema"),
            ("user", "analiza"),
        ]
        assert fallbacks == []
    else:
        assert request.attachment_context is None
        assert len(fallbacks) == 1
        rendered = repr(request.messages)
        assert "provider-image.png" in rendered
        assert str(source) not in rendered
        assert str(tmp_path) not in rendered


def test_text_fallback_is_present_once_before_prompt_budget_enforcement(tmp_path: Path) -> None:
    conversation_id = "conversation-budgeted-fallback"
    engine = ChatbotEngine.create_for_conversation(
        conversation_id=conversation_id,
        data_root=tmp_path / "nexo-data",
        resume_jobs=False,
    )
    assert engine.conversation_scope_store is not None
    store = ConversationAttachmentStore(
        engine.conversation_scope_store.conversation_dir(conversation_id),
        conversation_id,
    )
    source = tmp_path / "budget.txt"
    source.write_text("evidencia presupuestada", encoding="utf-8")
    ref = store.stage(source, source=AttachmentSource.PICKER, mime_type="text/plain")
    attachment_context = AttachmentTurnContextBuilder(store).build(
        conversation_id=conversation_id,
        attachment_ids=[ref.attachment_id],
        user_input="analiza",
    )
    route = RouteDecision(
        mode_override=None,
        model_alias="local_fast",
        requires_retrieval=False,
        deep_analysis=False,
        deterministic_response=None,
        reason="attachment_turn",
        reasoning_effort=ReasoningEffort.NONE,
    )
    seen_by_budget: list[dict[str, str]] = []

    def capture_budget(messages, _profile, _effort):
        for message in messages:
            assert isinstance(message.get("content"), str)
            seen_by_budget.append(dict(message))
        return messages, 10, 100, 0

    with patch.object(engine.response_cycle, "_enforce_prompt_budget", side_effect=capture_budget):
        prepared, *_budgets = engine.response_cycle._prepare_messages_for_alias(
            alias="local_fast",
            user_input="analiza",
            agent_query="analiza",
            effective_mode="programacion",
            route=route,
            context_text="",
            attachment_context=attachment_context,
        )

    assert prepared == seen_by_budget
    fallbacks = [
        message for message in seen_by_budget if message.get("content", "").startswith("Fallback textual de adjuntos")
    ]
    assert len(fallbacks) == 1
    assert "evidencia presupuestada" in fallbacks[0]["content"]
    assert seen_by_budget[-1] == {"role": "user", "content": "analiza"}
    assert str(source) not in repr(seen_by_budget)
    assert str(tmp_path) not in repr(seen_by_budget)
