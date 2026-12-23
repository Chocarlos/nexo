"""attachment.extraction.update: correccion persistente del preview extraido (NEXO-4pb.16).

Se ejecuta el handler REAL contra el adaptador y el almacen cifrado reales (sin dobles del store): lo
que se prueba es que la correccion se guarda con comparacion de revision, que los turnos siguientes la
consumen, que sobrevive a un reinicio y que ningun rechazo deja nada guardado.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import nexo.bridge.handlers.attachment_extraction as handler_module
import nexo.bridge.protocol as protocol
from nexo.attachment_artifacts import AttachmentArtifactConflictError
from nexo.attachment_turn_context import AttachmentTurnContextBuilder
from nexo.bridge.attachment_payload import CORRECTION_PREVIEW_MAX_CHARS
from nexo.bridge.handlers import RequestContext
from nexo.bridge.handlers.attachment_extraction import ERROR_CODE_PREFIX, FEATURE_NAME, features, handlers
from nexo.bridge.production_services import ConversationAttachmentServiceAdapter
from nexo.bridge.service_ports import AttachmentExtractionCorrectionPort
from nexo.conversation_attachments import AttachmentNotFoundError, ConversationAttachmentStore
from nexo.conversation_scope import ConversationScope, ConversationScopeStore

REQUEST = "attachment.extraction.update"


class _Run:
    """Contexto de request con emision capturada y ``defer`` sincrono."""

    def __init__(self, port: object | None, scope: ConversationScope, conversation_id: str = "conv-a") -> None:
        self.events: list[dict[str, Any]] = []
        self.context = RequestContext(
            request_type=REQUEST,
            conversation_id=conversation_id,
            request_id="req-1",
            emit=self.events.append,
            scope=lambda: scope,
            session=lambda: (_ for _ in ()).throw(AssertionError("el handler no necesita la sesion")),
            attachments=lambda: port,
            defer=lambda action: action(),
        )

    def send(self, **fields: Any) -> list[dict[str, Any]]:
        self.events.clear()
        request = {"type": REQUEST, "id": "req-1", "conversation_id": self.context.conversation_id, **fields}
        handler_module.handle(self.context, request)
        return list(self.events)


class _Fixture:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.scope_store = ConversationScopeStore(tmp_path / "nexo-data")
        self.scope = self.scope_store.create("conv-a")
        self.adapter = ConversationAttachmentServiceAdapter(self.scope_store)

    def stage(
        self, name: str = "nota.txt", text: str = "contenido original", scope: ConversationScope | None = None
    ) -> str:
        source = (self.tmp_path / name).resolve()
        # Bytes exactos: write_text traduciria los saltos de linea en Windows y cambiaria el preview esperado.
        source.write_bytes(text.encode("utf-8"))
        target_scope = scope or self.scope
        refs = tuple(
            self.adapter.stage(
                target_scope,
                ({"source_path": str(source), "source": "picker"},),
                operation_id=f"stage:{name}",
                progress=lambda value: None,
                cancel_event=threading.Event(),
            )
        )
        return refs[0].attachment_id

    def run(self, scope: ConversationScope | None = None, port: object | None = ...) -> _Run:  # type: ignore[assignment]
        return _Run(self.adapter if port is ... else port, scope or self.scope)

    def record(self, attachment_id: str):
        store = ConversationAttachmentStore.for_existing_scope(self.scope_store, "conv-a")
        return store.load_artifact_record(attachment_id, conversation_id="conv-a")


@pytest.fixture
def fx(tmp_path: Path) -> _Fixture:
    return _Fixture(tmp_path)


def _error_code(events: list[dict[str, Any]]) -> str:
    assert len(events) == 1 and events[0]["type"] == "error", events
    assert events[0]["id"] == "req-1" and events[0]["conversation_id"] == "conv-a"
    code = events[0]["code"]
    assert code.startswith(ERROR_CODE_PREFIX)
    return code[len(ERROR_CODE_PREFIX) :]


def test_the_real_adapter_satisfies_the_optional_port_and_the_feature_is_announced(fx: _Fixture) -> None:
    assert isinstance(fx.adapter, AttachmentExtractionCorrectionPort)
    registry = handlers()
    assert set(registry) == {REQUEST} == set(protocol.ATTACHMENT_EXTRACTION_EDIT_REQUEST_TYPES)
    assert features(registry, fx.adapter) == {FEATURE_NAME: 1}


def test_the_feature_is_not_announced_without_a_capable_port_or_handler(fx: _Fixture) -> None:
    class Legacy:
        def extraction(self, scope: object, attachment_id: str) -> dict[str, object]:
            return {}

    assert features(handlers(), None) == {}
    assert features(handlers(), Legacy()) == {}
    assert features({}, fx.adapter) == {}
    assert features({REQUEST: lambda context, request: None}, fx.adapter) == {}


def test_the_request_is_a_feature_not_a_core_request() -> None:
    assert REQUEST in protocol.REQUEST_TYPES
    assert REQUEST not in protocol.CORE_REQUEST_TYPES


def test_getter_now_carries_the_artifact_with_revision_and_full_preview(fx: _Fixture) -> None:
    attachment_id = fx.stage(text="primera linea\nsegunda linea")
    extraction = fx.adapter.extraction(fx.scope, attachment_id)
    artifact = extraction["artifact"]
    assert isinstance(artifact, dict)
    assert artifact["revision"] == 1 and artifact["corrected_at"] is None
    assert artifact["preview"] == "primera linea\nsegunda linea"
    assert extraction["status"] == "extracted" and extraction["text"] == artifact["preview"]
    assert not any("path" in key.casefold() or "uri" in key.casefold() for key in artifact)


def test_update_saves_a_new_revision_and_answers_ack_then_the_updated_extraction(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    events = fx.run().send(attachment_id=attachment_id, preview="texto corregido por la persona", expected_revision=1)
    assert [event["type"] for event in events] == ["ack", "attachment.extraction.result"]
    assert all(event["id"] == "req-1" and event["conversation_id"] == "conv-a" for event in events)
    result = events[1]
    assert result["attachment_id"] == attachment_id
    artifact = result["extraction"]["artifact"]
    assert artifact["preview"] == "texto corregido por la persona"
    assert artifact["revision"] == 2 and artifact["corrected_at"] is not None
    assert artifact["phase"] == "ready" and artifact["depth"] == "semantic"
    assert any("corregido por el usuario" in warning for warning in artifact["warnings"])
    assert fx.record(attachment_id).revision == 2


def test_the_next_turn_consumes_the_correction_and_it_survives_a_restart(fx: _Fixture) -> None:
    attachment_id = fx.stage(text="original")
    fx.adapter.extraction(fx.scope, attachment_id)
    fx.run().send(attachment_id=attachment_id, preview="lo que Nexo debe leer", expected_revision=1)

    store = ConversationAttachmentStore.for_existing_scope(fx.scope_store, "conv-a")
    context = AttachmentTurnContextBuilder(store).build(
        conversation_id="conv-a", attachment_ids=(attachment_id,), user_input="resume"
    )
    assert context.context_bundle.items[0].sanitized_preview == "lo que Nexo debe leer"

    # Reinicio: otro adaptador y otro almacen sobre los mismos datos en disco.
    restarted = ConversationAttachmentServiceAdapter(ConversationScopeStore(fx.tmp_path / "nexo-data"))
    again = restarted.extraction(fx.scope, attachment_id)
    assert again["artifact"]["revision"] == 2 and again["artifact"]["preview"] == "lo que Nexo debe leer"
    assert again["text"] == "lo que Nexo debe leer"


def test_a_stale_revision_is_a_conflict_and_changes_nothing(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    run = fx.run()
    run.send(attachment_id=attachment_id, preview="primera", expected_revision=1)
    stale = run.send(attachment_id=attachment_id, preview="otra distinta", expected_revision=1)
    assert _error_code(stale) == "conflict"
    assert fx.record(attachment_id).preview == "primera" and fx.record(attachment_id).revision == 2
    # Con la revision vigente si se acepta, y cada guardado sube la revision de uno en uno.
    ok = run.send(attachment_id=attachment_id, preview="tercera", expected_revision=2)
    assert ok[1]["extraction"]["artifact"]["revision"] == 3


def test_a_revision_ahead_of_the_store_is_also_a_conflict(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    assert _error_code(fx.run().send(attachment_id=attachment_id, preview="x", expected_revision=5)) == "conflict"
    assert fx.record(attachment_id).revision == 1


def test_update_without_a_prior_read_materializes_the_derived_record_first(fx: _Fixture) -> None:
    attachment_id = fx.stage(text="nunca abierto")
    assert fx.record(attachment_id) is None
    events = fx.run().send(attachment_id=attachment_id, preview="corregido sin lectura previa", expected_revision=1)
    assert [event["type"] for event in events] == ["ack", "attachment.extraction.result"]
    assert fx.record(attachment_id).revision == 2


def test_two_concurrent_corrections_with_the_same_revision_have_exactly_one_winner(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def attempt(text: str) -> None:
        barrier.wait()
        try:
            fx.adapter.correct_extraction(fx.scope, attachment_id, preview=text, expected_revision=1)
            outcomes.append("saved")
        except AttachmentArtifactConflictError:
            outcomes.append("conflict")

    threads = [threading.Thread(target=attempt, args=(text,)) for text in ("uno", "dos")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(outcomes) == ["conflict", "saved"]
    assert fx.record(attachment_id).revision == 2


def test_an_attachment_of_another_conversation_cannot_be_corrected(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    other_scope = fx.scope_store.create("conv-b")
    other = _Run(fx.adapter, other_scope, conversation_id="conv-b")
    events = other.send(attachment_id=attachment_id, preview="intruso", expected_revision=1)
    assert events[0]["type"] == "error" and events[0]["code"] == f"{ERROR_CODE_PREFIX}not_found"
    assert fx.record(attachment_id).preview == "contenido original"


def test_a_forged_scope_fails_closed_without_leaking_internal_detail(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    # Mismo conversation_id pero otro scratch: el adaptador no reconoce al owner persistido.
    forged = replace(fx.scope, scratch_directory=fx.tmp_path / "otro-scratch")
    events = _Run(fx.adapter, forged).send(attachment_id=attachment_id, preview="x", expected_revision=1)
    assert events[0]["type"] == "error" and events[0]["code"] == f"{ERROR_CODE_PREFIX}error"
    assert events[0]["message"] == "attachment.extraction.update: PermissionError"
    assert fx.record(attachment_id).revision == 1


@pytest.mark.parametrize(
    ("preview", "reason"),
    [
        ("lee /etc/passwd", "path"),
        ("C:\\Users\\persona\\clave.txt", "path"),
        ("api_key=abc123", "secret"),
        ("abre file:///etc/hosts", "scheme"),
        ("https://usuario:clave@host/x", "url"),
        ("https://example.com/p?x=1", "url"),
        ("a\u0000b", "invalid"),
        ("ancho\u200bcero", "control"),
    ],
)
def test_content_the_renderer_would_drop_is_rejected_before_saving(fx: _Fixture, preview: str, reason: str) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    events = fx.run().send(attachment_id=attachment_id, preview=preview, expected_revision=1)
    expected = reason if reason == "invalid" else f"rejected_{reason}"
    assert _error_code(events) == expected
    assert fx.record(attachment_id).revision == 1 and fx.record(attachment_id).preview == "contenido original"


def test_a_hundred_thousand_characters_are_accepted_and_one_more_is_not(fx: _Fixture) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    run = fx.run()
    big = "palabra " * (CORRECTION_PREVIEW_MAX_CHARS // 8)
    ok = run.send(attachment_id=attachment_id, preview=big, expected_revision=1)
    assert [event["type"] for event in ok] == ["ack", "attachment.extraction.result"]
    assert len(ok[1]["extraction"]["artifact"]["preview"]) == len(big)
    too_big = run.send(attachment_id=attachment_id, preview=big + "x" * 9, expected_revision=2)
    assert _error_code(too_big) == "invalid"
    assert fx.record(attachment_id).revision == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"preview": "x", "expected_revision": 1},
        {"attachment_id": "a/b", "preview": "x", "expected_revision": 1},
        {"attachment_id": "", "preview": "x", "expected_revision": 1},
        {"attachment_id": "ATTACHMENT", "preview": 5, "expected_revision": 1},
        {"attachment_id": "ATTACHMENT", "preview": "x"},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": 0},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": -1},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": True},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": 1.0},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": "1"},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": 2**31},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": 1, "path": "C:/x"},
        {"attachment_id": "ATTACHMENT", "preview": "x", "expected_revision": 1, "text": "otro"},
    ],
)
def test_malformed_requests_are_rejected_without_touching_the_port(fx: _Fixture, fields: dict[str, Any]) -> None:
    attachment_id = fx.stage()
    fx.adapter.extraction(fx.scope, attachment_id)
    calls: list[tuple] = []

    class Spy:
        def correct_extraction(self, *args: Any, **kwargs: Any) -> dict[str, object]:
            calls.append((args, kwargs))
            return {}

    prepared = {key: (attachment_id if value == "ATTACHMENT" else value) for key, value in fields.items()}
    events = fx.run(port=Spy()).send(**prepared)
    assert _error_code(events) == "invalid"
    assert calls == []
    assert fx.record(attachment_id).revision == 1


def test_a_runtime_without_the_capability_answers_unavailable(fx: _Fixture) -> None:
    attachment_id = fx.stage()

    class Legacy:
        def extraction(self, scope: object, attachment_id: str) -> dict[str, object]:
            return {}

    for port in (None, Legacy()):
        events = fx.run(port=port).send(attachment_id=attachment_id, preview="x", expected_revision=1)
        assert _error_code(events) == "unavailable"


def test_failures_report_only_the_exception_type_and_a_vanished_attachment_is_not_found(fx: _Fixture) -> None:
    attachment_id = fx.stage()

    class Exploding:
        def correct_extraction(self, *args: Any, **kwargs: Any) -> dict[str, object]:
            raise RuntimeError("detalle interno con C:/datos/secreto")

    events = fx.run(port=Exploding()).send(attachment_id=attachment_id, preview="x", expected_revision=1)
    assert _error_code(events) == "error"
    assert events[0]["message"] == "attachment.extraction.update: RuntimeError"

    class Vanished:
        def correct_extraction(self, *args: Any, **kwargs: Any) -> dict[str, object]:
            raise AttachmentNotFoundError("ya no existe")

    assert (
        _error_code(fx.run(port=Vanished()).send(attachment_id=attachment_id, preview="x", expected_revision=1))
        == "not_found"
    )


def test_a_result_that_would_expose_a_path_is_never_sent(fx: _Fixture) -> None:
    attachment_id = fx.stage()

    class Leaky:
        def correct_extraction(self, *args: Any, **kwargs: Any) -> dict[str, object]:
            return {"status": "extracted", "source_path": "C:/Users/persona/a.txt"}

    events = fx.run(port=Leaky()).send(attachment_id=attachment_id, preview="x", expected_revision=1)
    assert _error_code(events) == "error"
    assert not any(event["type"] == "attachment.extraction.result" for event in events)


def test_the_multiplexer_advertises_the_feature_and_dispatches_the_request(tmp_path: Path) -> None:
    """Cableado real del multiplexor: ready anuncia la feature y el request llega al handler."""

    from nexo.bridge.multiplexer import BridgeMultiplexer
    from tests.test_bridge_graph import _engine

    calls: list[dict[str, Any]] = []

    class Port:
        def extraction(self, scope: object, attachment_id: str) -> dict[str, object]:
            return {"status": "extracted", "text": "x"}

        def correct_extraction(self, scope: object, attachment_id: str, *, preview: str, expected_revision: int):
            calls.append({"attachment_id": attachment_id, "preview": preview, "expected_revision": expected_revision})
            return {"status": "extracted", "text": preview, "artifact": {"revision": expected_revision + 1}}

    seen: list[dict[str, Any]] = []
    engines: dict[str, Any] = {}
    done = threading.Event()

    def factory(conversation: str) -> Any:
        return engines.setdefault(conversation, _engine(tmp_path / conversation, conversation))

    def emit(event: dict[str, Any]) -> None:
        seen.append(event)
        if event.get("id") == "upd" and event["type"] in {"attachment.extraction.result", "error"}:
            done.set()

    mux = BridgeMultiplexer(factory, emit, initial_conversation_id="a", attachments=Port())  # type: ignore[arg-type]
    try:
        mux.handle({"type": "hello", "id": "hello"})
        ready = [event for event in seen if event["type"] == "ready"][-1]
        assert ready["capabilities"]["features"][FEATURE_NAME] == 1
        assert REQUEST not in ready["capabilities"]["core"]["requests"]
        attachment_id = "att_" + "a" * 64
        mux.handle(
            {
                "type": REQUEST,
                "id": "upd",
                "conversation_id": "a",
                "attachment_id": attachment_id,
                "preview": "texto nuevo",
                "expected_revision": 3,
            }
        )
        assert done.wait(10), seen
    finally:
        mux.close()
    assert calls == [{"attachment_id": attachment_id, "preview": "texto nuevo", "expected_revision": 3}]
    result = [event for event in seen if event.get("id") == "upd" and event["type"] == "attachment.extraction.result"]
    assert result and result[0]["extraction"]["artifact"]["revision"] == 4


def test_without_a_capable_port_the_multiplexer_does_not_advertise_the_feature(tmp_path: Path) -> None:
    from nexo.bridge.multiplexer import BridgeMultiplexer
    from tests.test_bridge_graph import _engine

    seen: list[dict[str, Any]] = []
    engines: dict[str, Any] = {}

    def factory(conversation: str) -> Any:
        return engines.setdefault(conversation, _engine(tmp_path / conversation, conversation))

    mux = BridgeMultiplexer(factory, seen.append, initial_conversation_id="a")
    try:
        mux.handle({"type": "hello", "id": "hello"})
        ready = [event for event in seen if event["type"] == "ready"][-1]
        assert FEATURE_NAME not in ready["capabilities"]["features"]
    finally:
        mux.close()
