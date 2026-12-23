from __future__ import annotations

import json
from pathlib import Path

import pytest

import nexo.cloud_retry_store as retry_module
from nexo.cloud_retry_store import CloudRetrySnapshot, CloudRetryStore
from nexo.llm_providers.base import (
    AttachmentContent,
    AttachmentDelivery,
    ModelContentKind,
    ModelMessage,
    TextContent,
)


def _snapshot(*, messages: tuple[ModelMessage, ...] | None = None) -> CloudRetrySnapshot:
    return CloudRetrySnapshot(
        attempt_id="attempt-1",
        conversation_id="conversation-1",
        selected_cloud_profile="cloud-profile",
        profile_fingerprint="a" * 64,
        reason="local unavailable",
        reasoning_effort="high",
        messages=messages or (ModelMessage(role="user", content="private prompt"),),
    )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("attempt_id", "../escape", "attempt_id"),
        ("conversation_id", "", "conversation_id"),
        ("selected_cloud_profile", "bad/profile", "selected_cloud_profile"),
        ("profile_fingerprint", "A" * 64, "profile_fingerprint"),
        ("reason", 3, "metadata"),
        ("reasoning_effort", None, "metadata"),
    ],
)
def test_snapshot_rejects_invalid_identity_and_metadata(field: str, value: object, message: str) -> None:
    payload = {
        "attempt_id": "attempt-1",
        "conversation_id": "conversation-1",
        "selected_cloud_profile": "cloud-profile",
        "profile_fingerprint": "a" * 64,
        "reason": "reason",
        "reasoning_effort": "high",
        "messages": (ModelMessage(role="user", content="prompt"),),
    }
    payload[field] = value

    with pytest.raises(ValueError, match=message):
        CloudRetrySnapshot(**payload)  # type: ignore[arg-type]


def test_snapshot_round_trip_preserves_text_and_opaque_attachment_contract() -> None:
    snapshot = _snapshot(
        messages=(
            ModelMessage(role="system", content="policy"),
            ModelMessage(
                role="user",
                content=(
                    TextContent("inspect"),
                    AttachmentContent(
                        attachment_id="a" * 32,
                        conversation_id="conversation-1",
                        media_type="image/png",
                        display_name="diagram.png",
                        kind=ModelContentKind.IMAGE,
                        delivery=AttachmentDelivery.FILES,
                        purpose="model_input",
                        retention="request",
                    ),
                    AttachmentContent(
                        attachment_id="b" * 32,
                        conversation_id="conversation-1",
                        media_type="application/pdf",
                        display_name="design.pdf",
                        kind=ModelContentKind.PDF,
                        delivery=AttachmentDelivery.INLINE,
                    ),
                ),
            ),
        )
    )

    assert CloudRetrySnapshot.from_dict(snapshot.to_dict()) == snapshot


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update(extra=True),
        lambda payload: payload.update(schema_version=2),
        lambda payload: payload.update(messages="not-a-list"),
        lambda payload: payload.update(messages=[]),
        lambda payload: payload.update(messages=[{}] * 513),
        lambda payload: payload.update(attempt_id=""),
        lambda payload: payload.update(reason=4),
        lambda payload: payload.update(reasoning_effort=[]),
    ],
)
def test_snapshot_parser_rejects_noncanonical_envelopes(mutate) -> None:
    payload = _snapshot().to_dict()
    mutate(payload)

    with pytest.raises(ValueError):
        CloudRetrySnapshot.from_dict(payload)


@pytest.mark.parametrize(
    "message_payload",
    [
        None,
        {"role": "user"},
        {"role": "user", "content": "raw"},
        {"role": "", "content": {"kind": "text_message", "text": "x"}},
        {"role": "user", "content": {"kind": "text_message", "text": 1}},
        {"role": "user", "content": {"kind": "other", "items": []}},
        {"role": "user", "content": {"kind": "blocks", "items": "bad"}},
        {"role": "user", "content": {"kind": "blocks", "items": [{}] * 257}},
        {"role": "user", "content": {"kind": "blocks", "items": [None]}},
        {"role": "user", "content": {"kind": "blocks", "items": [{"kind": "text", "text": 1}]}},
        {"role": "user", "content": {"kind": "blocks", "items": [{"kind": "audio"}]}},
    ],
)
def test_snapshot_parser_rejects_malformed_private_messages(message_payload: object) -> None:
    payload = _snapshot().to_dict()
    payload["messages"] = [message_payload]

    with pytest.raises(ValueError):
        CloudRetrySnapshot.from_dict(payload)


def test_store_detects_every_envelope_tamper_and_wrong_binding(tmp_path: Path) -> None:
    store = CloudRetryStore(tmp_path / "private")
    fingerprint = store.save("job-1", _snapshot())
    path = store._path("job-1")
    original = json.loads(path.read_text(encoding="utf-8"))

    assert store.load("job-1", expected_fingerprint=fingerprint) == _snapshot()
    with pytest.raises(ValueError, match="Fingerprint"):
        store.load("job-1", expected_fingerprint="not-a-mac")
    with pytest.raises(ValueError, match="no coincide"):
        store.load("job-1", expected_fingerprint="b" * 64)

    for envelope, message in (
        ({"schema_version": 1}, "Envelope"),
        ({"schema_version": 2, "payload": {}, "mac": "x"}, "Version"),
        ({"schema_version": 1, "payload": [], "mac": "x"}, "Version"),
        ({**original, "mac": 3}, "alterado"),
        ({**original, "mac": "0" * 64}, "alterado"),
        ({**original, "payload": {**original["payload"], "reason": "tampered"}}, "alterado"),
    ):
        path.write_text(json.dumps(envelope), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            store.load("job-1", expected_fingerprint=fingerprint)


def test_store_rejects_missing_corrupt_oversized_and_invalid_job_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = CloudRetryStore(tmp_path / "private")
    with pytest.raises(ValueError, match="ausente o corrupto"):
        store.load("missing", expected_fingerprint="a" * 64)

    path = store._path("job-corrupt")
    path.write_text("{bad", encoding="utf-8")
    with pytest.raises(ValueError, match="ausente o corrupto"):
        store.load("job-corrupt", expected_fingerprint="a" * 64)

    path.write_bytes(b"{}")
    original_limit = retry_module._MAX_SNAPSHOT_BYTES
    monkeypatch.setattr(retry_module, "_MAX_SNAPSHOT_BYTES", 1)
    with pytest.raises(ValueError, match="excede"):
        store.load("job-corrupt", expected_fingerprint="a" * 64)
    with pytest.raises(ValueError, match="excede"):
        store.save("job-large", _snapshot())
    monkeypatch.setattr(retry_module, "_MAX_SNAPSHOT_BYTES", original_limit)

    for job_id in ("", "../job", "job.json", "job:1"):
        with pytest.raises(ValueError, match="job_id"):
            store.delete(job_id)


def test_store_secret_is_private_stable_and_corruption_fails_closed(tmp_path: Path) -> None:
    store = CloudRetryStore(tmp_path / "private")
    first = store._secret()
    assert len(first) == 32
    assert store._secret() == first

    store._secret_path.write_bytes(b"short")
    with pytest.raises(ValueError, match="Clave"):
        store.save("job-key", _snapshot())


def test_store_delete_is_idempotent_and_canonicalization_rejects_nan(tmp_path: Path) -> None:
    store = CloudRetryStore(tmp_path / "private")
    store.delete("job-missing")
    store.save("job-delete", _snapshot())
    store.delete("job-delete")
    assert not store._path("job-delete").exists()

    with pytest.raises(ValueError, match="serializable"):
        retry_module._canonical({"value": float("nan")})


def test_private_permission_hardening_is_best_effort(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_text("x", encoding="utf-8")

    def deny(_path: Path, _mode: int, *, follow_symlinks: bool = True) -> None:
        del follow_symlinks
        raise OSError("unsupported")

    monkeypatch.setattr(Path, "chmod", deny)
    retry_module._make_private(path)
