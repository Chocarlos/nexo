"""Contrato JSON del bridge: Python es la fuente unica y el archivo commiteado no deriva."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from nexo.bridge import contract_export, contract_fields, protocol
from nexo.mission_mode import MissionMode
from nexo.turn_modes import TURN_MODE_CONTROLS, TURN_MODES

_ROOT = Path(__file__).resolve().parents[1]
_COMMITTED = _ROOT / "docs" / "contracts" / "desktop-bridge.contract.json"
_DOC = _ROOT / "docs" / "contracts" / "desktop-bridge.md"


def test_committed_contract_matches_fresh_render() -> None:
    assert _COMMITTED.is_file(), f"falta {_COMMITTED}; generalo con: {contract_export.REGENERATE_COMMAND}"
    assert _COMMITTED.read_text(encoding="utf-8") == contract_export.render_contract(), (
        "docs/contracts/desktop-bridge.contract.json esta desactualizado respecto de "
        f"protocol.py/contract_fields.py; regeneralo con: {contract_export.REGENERATE_COMMAND}"
    )


def test_default_cli_path_is_the_committed_contract() -> None:
    assert contract_export.CONTRACT_PATH == _COMMITTED


def test_contract_doc_points_to_the_generated_json() -> None:
    text = _DOC.read_text(encoding="utf-8")
    assert _COMMITTED.name in text
    assert contract_export.REGENERATE_COMMAND in text


def test_contract_mirrors_protocol_identity_types_and_enums() -> None:
    contract = contract_export.build_contract()

    assert contract["schema_version"] == contract_export.CONTRACT_SCHEMA_VERSION == 1
    assert contract["contract"] == protocol.CONTRACT_NAME
    assert contract["protocol_version"] == protocol.PROTOCOL_VERSION
    assert contract["ready_capabilities"] == {
        "fields": sorted(contract_fields.READY_CAPABILITIES_FIELDS),
        "core_fields": sorted(contract_fields.READY_CORE_FIELDS),
        "feature_versions": "positive_integer",
        "announced_features": dict(sorted(protocol.ANNOUNCED_FEATURES.items())),
    }
    assert contract["ready_capabilities"]["announced_features"] == {
        "mission_mode": 1,
        "mission_mode_limits": 1,
        "turn_routing": 1,
        "turn_details": 1,
        "turn_outcome": 1,
    }
    assert contract["request_types"] == sorted(protocol.REQUEST_TYPES)
    assert contract["global_request_types"] == sorted(protocol.GLOBAL_REQUEST_TYPES)
    assert contract["event_types"] == sorted(protocol.EVENT_TYPES)
    assert set(contract["requests"]) == protocol.REQUEST_TYPES
    assert set(contract["events"]) == protocol.EVENT_TYPES
    assert contract["enums"] == {
        "response_modes": list(TURN_MODES),
        "response_mode_controls": list(TURN_MODE_CONTROLS),
        "cloud_data_categories": ["prompt_text", "conversation_context", "attachments"],
        "cloud_routing_statuses": ["none", "returned", "unconfirmed", "awaiting_approval"],
        "approval_kinds": sorted(protocol.APPROVAL_KINDS),
        "mission_modes": [mode.value for mode in MissionMode],
        "model_blocker_codes": ["license:cloud_profiles"],
        "turn_layer_codes": list(protocol.TURN_LAYER_CODES),
        "runtime_statuses": sorted(protocol.RUNTIME_STATUSES),
        "turn_statuses": sorted(
            {protocol.TURN_OK, protocol.TURN_ERROR, protocol.TURN_AWAITING_APPROVAL, protocol.TURN_CANCELLED}
        ),
    }
    # 'status' es request Y evento con shapes distintos: cada direccion conserva el suyo.
    assert contract["requests"]["status"]["fields"] == ["conversation_id", "id", "type"]
    assert contract["events"]["status"]["fields"] == ["conversation_id", "snapshot", "type"]


def test_exported_limits_and_patterns_are_the_ones_the_validators_enforce() -> None:
    contract = contract_export.build_contract()
    limits = contract["limits"]

    assert limits["min_parallelism"] <= limits["default_parallelism"] <= limits["max_parallelism"]
    assert protocol.validate_parallelism(limits["max_parallelism"]) == limits["max_parallelism"]
    assert protocol.validate_parallelism(limits["min_parallelism"]) == limits["min_parallelism"]
    for out_of_range in (limits["min_parallelism"] - 1, limits["max_parallelism"] + 1):
        with pytest.raises(ValueError):
            protocol.validate_parallelism(out_of_range)
    ids = [f"att-{index}" for index in range(limits["max_attachment_ids"])]
    assert len(protocol.validate_attachment_ids(ids)) == limits["max_attachment_ids"]
    with pytest.raises(ValueError):
        protocol.validate_attachment_ids([*ids, "att-extra"])
    longest_id = "a" * limits["max_attachment_id_chars"]
    assert protocol.validate_attachment_ids([longest_id]) == (longest_id,)
    with pytest.raises(ValueError):
        protocol.validate_attachment_ids([longest_id + "a"])
    assert limits["max_attachment_stage_items"] == protocol.MAX_ATTACHMENT_STAGE_ITEMS
    assert limits["max_thumbnail_bytes"] == protocol.MAX_THUMBNAIL_BYTES

    patterns = contract["patterns"]
    for name, validate in (
        ("conversation_id", protocol.validate_conversation_id),
        ("operation_id", protocol.validate_operation_id),
    ):
        longest = "a" * 128
        assert re.fullmatch(patterns[name], longest)
        assert validate(longest) == longest
        assert re.fullmatch(patterns[name], longest + "a") is None
        with pytest.raises(ValueError):
            validate(longest + "a")
    assert re.fullmatch(patterns["credential_name"], "OPENAI_API_KEY")
    assert protocol.validate_credential_name("OPENAI_API_KEY") == "OPENAI_API_KEY"
    assert re.fullmatch(patterns["credential_name"], "openai_api_key") is None
    with pytest.raises(ValueError):
        protocol.validate_credential_name("openai_api_key")


def test_field_table_covers_every_wire_type_and_scopes_conversation_requests() -> None:
    assert set(contract_fields.REQUEST_FIELDS) == protocol.REQUEST_TYPES
    assert set(contract_fields.EVENT_FIELDS) == protocol.EVENT_TYPES
    for table in (contract_fields.REQUEST_FIELDS, contract_fields.EVENT_FIELDS):
        for wire_type, fields in table.items():
            assert "type" in fields, wire_type
    for request_type, fields in contract_fields.REQUEST_FIELDS.items():
        # 0.5.0: todo request conversacional lleva conversation_id; los globales no.
        assert ("conversation_id" in fields) == (request_type in protocol.CONVERSATION_REQUEST_TYPES), request_type
    assert "source_path" not in contract_fields.DTO_FIELDS["AttachmentRef"]


def test_typed_fields_are_serialized_with_optionality_and_type() -> None:
    contract = contract_export.build_contract()

    assert contract["requests"]["chat"]["types"]["attachment_ids"] == {"optional": True, "type": "string[]"}
    assert contract["events"]["attachment.staged"]["types"]["attachments"] == {
        "optional": False,
        "type": "AttachmentRef[]",
    }
    assert "types" not in contract["requests"]["hello"]
    assert contract["dtos"]["AttachmentStageItem"] == {"fields": ["source", "source_path"]}
    assert set(contract["dtos"]["AttachmentRef"]["types"]) == set(contract["dtos"]["AttachmentRef"]["fields"])


def test_render_fails_closed_when_the_field_table_drifts(monkeypatch: pytest.MonkeyPatch) -> None:
    drifted = {name: fields for name, fields in contract_fields.REQUEST_FIELDS.items() if name != "chat"}
    drifted["chat.legacy"] = frozenset({"type"})
    monkeypatch.setattr(contract_fields, "REQUEST_FIELDS", drifted)

    with pytest.raises(ValueError, match=r"requests: .*faltan \['chat'\], sobran \['chat\.legacy'\]"):
        contract_export.build_contract()


def test_render_fails_closed_on_a_signature_for_an_undeclared_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        contract_fields,
        "EVENT_SIGNATURES",
        {**contract_fields.EVENT_SIGNATURES, "log": {"secret": (False, "string")}},
    )

    with pytest.raises(ValueError, match=r"events: firmas para campos no declarados: \['log\.secret'\]"):
        contract_export.build_contract()


def test_render_is_deterministic_ascii_json_with_trailing_newline() -> None:
    rendered = contract_export.render_contract()

    assert rendered == contract_export.render_contract()
    assert rendered.endswith("}\n")
    assert rendered.isascii()
    assert json.loads(rendered) == contract_export.build_contract()


def test_write_then_check_round_trip_on_a_tmp_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "nested" / "contract.json"

    assert contract_export.main(["--write", "--path", str(target)]) == 0
    assert target.read_bytes() == contract_export.render_contract().encode("utf-8")
    assert contract_export.main(["--check", "--path", str(target)]) == 0
    out = capsys.readouterr().out
    assert "Contrato escrito" in out
    assert "Contrato al dia" in out


def test_check_reports_a_stale_contract_with_the_regenerate_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "contract.json"
    target.write_text("{}\n", encoding="utf-8")

    assert contract_export.main(["--check", "--path", str(target)]) == 1
    assert contract_export.REGENERATE_COMMAND in capsys.readouterr().err


def test_check_fails_when_the_contract_is_missing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert contract_export.main(["--check", "--path", str(tmp_path / "missing.json")]) == 1
    assert "ausente" in capsys.readouterr().err


def test_check_accepts_a_crlf_checkout(tmp_path: Path) -> None:
    target = tmp_path / "contract.json"
    target.write_bytes(contract_export.render_contract().replace("\n", "\r\n").encode("utf-8"))

    assert contract_export.main(["--check", "--path", str(target)]) == 0


def test_default_mode_prints_the_contract_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    assert contract_export.main([]) == 0
    assert capsys.readouterr().out == contract_export.render_contract()


def test_write_and_check_are_mutually_exclusive(tmp_path: Path) -> None:
    target = tmp_path / "contract.json"

    with pytest.raises(SystemExit) as excinfo:
        contract_export.main(["--write", "--check", "--path", str(target)])

    assert excinfo.value.code == 2
    assert not target.exists()


def test_module_cli_checks_the_committed_contract() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "nexo.bridge.contract_export", "--check"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Contrato al dia" in completed.stdout
