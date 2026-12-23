"""Regla de contenido del texto corregido y saneado de payloads de adjuntos (NEXO-4pb.16)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nexo.bridge.attachment_payload import (
    CORRECTION_PREVIEW_MAX_CHARS,
    CorrectionPreviewRejected,
    protocol_safe_attachment_payload,
    validate_correction_preview,
)

CASES_FILE = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "attachment-correction-preview.cases.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_shared_case_table_matches_the_renderer_rule(case: dict) -> None:
    """La misma tabla la ejecuta desktop/src/main/ndjson.test.ts contra safeExtractedText."""

    if case["reject"] is None:
        assert validate_correction_preview(case["text"]) == case["text"]
        return
    with pytest.raises(CorrectionPreviewRejected) as raised:
        validate_correction_preview(case["text"])
    assert raised.value.reason == case["reject"]


def test_the_table_covers_every_rejection_reason_and_accepts_something() -> None:
    reasons = {case["reject"] for case in CASES}
    assert {"control", "secret", "scheme", "path", "url"} <= reasons
    assert None in reasons


def test_non_strings_and_oversized_texts_are_rejected_with_their_own_reason() -> None:
    for value in (None, 3, b"bytes", ["a"], {"a": 1}):
        with pytest.raises(CorrectionPreviewRejected) as raised:
            validate_correction_preview(value)
        assert raised.value.reason == "type"
    assert validate_correction_preview("a" * CORRECTION_PREVIEW_MAX_CHARS)
    with pytest.raises(CorrectionPreviewRejected) as raised:
        validate_correction_preview("a" * (CORRECTION_PREVIEW_MAX_CHARS + 1))
    assert raised.value.reason == "length"


def test_a_rejection_never_echoes_the_offending_text() -> None:
    secret = "password: super-secreto-1234"
    with pytest.raises(CorrectionPreviewRejected) as raised:
        validate_correction_preview(secret)
    assert "super-secreto" not in str(raised.value)


def test_empty_text_is_valid_so_a_user_can_clear_a_bad_extraction() -> None:
    assert validate_correction_preview("") == ""
    assert validate_correction_preview("   \n") == "   \n"


def test_protocol_safe_payload_still_rejects_paths_uris_and_unserializable_values() -> None:
    assert protocol_safe_attachment_payload({"status": "extracted", "text": "ok", "warnings": ["w"]})
    for bad in (
        {"path": "x"},
        {"nested": {"file_uri": "x"}},
        {"text": "file:///etc/passwd"},
        {"text": "/etc/passwd"},
        {"text": "C:\\Users\\x"},
        {"text": object()},
    ):
        with pytest.raises(ValueError):
            protocol_safe_attachment_payload(bad)
    with pytest.raises(ValueError):
        protocol_safe_attachment_payload({"text": "x" * (600 * 1024)})
