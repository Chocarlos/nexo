"""Protocolo NDJSON del bridge de escritorio: framing, BOM y round-trip."""

from __future__ import annotations

import json

import pytest

from nexo.bridge import protocol


def test_encode_event_is_single_line_json():
    event = {"type": protocol.EVT_TOKEN, "turn_id": "t1", "draft_seq": 0, "text": "hola"}
    line = protocol.encode_event(event)
    assert "\n" not in line
    assert json.loads(line) == event


def test_encode_event_preserves_unicode():
    line = protocol.encode_event({"type": protocol.EVT_MESSAGE, "text": "cafe con enye n"})
    # ensure_ascii=False: los acentos/enye no se escapan a \uXXXX.
    assert "\\u" not in line


def test_decode_request_parses_object():
    assert protocol.decode_request('{"type": "chat", "text": "hi"}\n') == {"type": "chat", "text": "hi"}


def test_decode_request_strips_bom():
    assert protocol.decode_request('﻿{"type": "hello"}') == {"type": "hello"}


def test_decode_request_rejects_invalid_json():
    with pytest.raises(ValueError):
        protocol.decode_request("{no es json}")


def test_decode_request_rejects_non_object():
    with pytest.raises(ValueError):
        protocol.decode_request('["a", "b"]')


def test_contract_identity_is_stable():
    assert protocol.CONTRACT_NAME == "nexo.desktop_bridge"
    assert protocol.PROTOCOL_VERSION == "0.7.0"
    assert protocol.REQ_CHAT in protocol.REQUEST_TYPES
    assert protocol.EVT_TOKEN in protocol.EVENT_TYPES
    assert protocol.EVT_CONVERSATION_HISTORY in protocol.EVENT_TYPES
    assert protocol.APPROVAL_KINDS == {
        "patch",
        "action",
        "plan",
        "cloud_fallback",
        "provider_egress",
    }


def test_chat_v050_accepts_attachment_only_and_rejects_legacy_paths():
    assert protocol.validate_chat_request({"text": "", "attachment_ids": ["att-1"]}) == ("", ("att-1",))
    with pytest.raises(ValueError, match="legacy"):
        protocol.validate_chat_request({"text": "", "attachments": [r"C:\\secret.txt"]})
    with pytest.raises(ValueError, match="attachment_id invalido"):
        protocol.validate_chat_request({"text": "", "attachment_ids": [r"C:\\secret.txt"]})
    with pytest.raises(ValueError, match="text o attachment_ids"):
        protocol.validate_chat_request({"text": ""})


@pytest.mark.parametrize("value", [None, "", "with space", "../escape", 3])
def test_conversation_id_validation_rejects_missing_or_forged_values(value):
    with pytest.raises(ValueError):
        protocol.validate_conversation_id(value)
