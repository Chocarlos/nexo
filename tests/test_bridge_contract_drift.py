"""Drift test del bridge: espejo TS y doc contra el contrato de fuente unica.

``docs/contracts/desktop-bridge.contract.json`` se genera desde ``protocol.py`` y
``contract_fields.py``; ``tests/test_bridge_contract_export.py`` exige que el
archivo commiteado iguale un render fresco. Aqui se compara contra ese JSON el
espejo TypeScript (``desktop/src/shared/protocol.ts``) con regex baratas, para
que el gate Python detecte drift del espejo sin correr Node. Ademas, espejando
``tests/test_http_contract_drift.py``, ``docs/contracts/desktop-bridge.md`` debe
mencionar cada ``type`` real de request/evento, igual que su par en ingles
``desktop-bridge.en.md``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from nexo.bridge import events, protocol

_ROOT = Path(__file__).resolve().parents[1]
_DOC = _ROOT / "docs" / "contracts" / "desktop-bridge.md"
_DOC_EN = _ROOT / "docs" / "contracts" / "desktop-bridge.en.md"
_DOCS = (_DOC, _DOC_EN)
_TS = _ROOT / "desktop" / "src" / "shared" / "protocol.ts"
_CONTRACT = _ROOT / "docs" / "contracts" / "desktop-bridge.contract.json"


def _doc_texts() -> list[tuple[str, str]]:
    return [(doc.name, doc.read_text(encoding="utf-8")) for doc in _DOCS]


def _contract() -> dict[str, Any]:
    return json.loads(_CONTRACT.read_text(encoding="utf-8"))


def test_contract_doc_exists():
    for doc in _DOCS:
        assert doc.is_file(), f"falta el contrato en {doc}"


def test_doc_declares_identity():
    for name, text in _doc_texts():
        assert protocol.CONTRACT_NAME in text, name
        assert protocol.PROTOCOL_VERSION in text, name


def test_doc_declares_every_request_type():
    for name, text in _doc_texts():
        missing = sorted(t for t in protocol.REQUEST_TYPES if f"`{t}`" not in text)
        assert not missing, f"{name}: tipos de request sin documentar: {missing}"


def test_doc_declares_every_event_type():
    for name, text in _doc_texts():
        missing = sorted(t for t in protocol.EVENT_TYPES if f"`{t}`" not in text)
        assert not missing, f"{name}: tipos de evento sin documentar: {missing}"


def test_request_and_event_types_are_disjoint_from_typos():
    # 'status' es intencionalmente request Y evento; el resto no se solapa.
    overlap = protocol.REQUEST_TYPES & protocol.EVENT_TYPES
    assert overlap == {"status"}, f"solapamiento inesperado request/evento: {overlap}"


def test_v050_event_shapes_are_stable_and_correlated():
    assert events.attachment_staged("a", "op-1", "op-1", [{"attachment_id": "att-1"}]) == {
        "type": "attachment.staged",
        "id": "op-1",
        "operation_id": "op-1",
        "attachments": [{"attachment_id": "att-1"}],
        "conversation_id": "a",
    }
    assert events.attachment_removed("a", 2, "att-1") == {
        "type": "attachment.removed",
        "id": 2,
        "attachment_id": "att-1",
        "conversation_id": "a",
    }
    assert events.model_catalog("a", [{"model_id": "m"}])["type"] == "model.catalog"
    assert events.model_changed("a", {"model_id": "m"}) == {
        "type": "model.changed",
        "model": {"model_id": "m"},
        "conversation_id": "a",
    }
    assert events.effort_changed("a", "medium")["effort"] == "medium"
    assert events.commands_catalog("a", [{"name": "help"}])["type"] == "commands.catalog"
    assert events.parallelism_changed(2) == {"type": "parallelism.changed", "parallelism": 2}
    changed = events.conversation_changed("a", {"title": "A"}, change="rename")
    assert changed == {
        "type": "conversation.changed",
        "conversation": {"title": "A", "conversation_id": "a"},
        "change": "rename",
        "conversation_id": "a",
    }


def _ts_union(name: str) -> set[str]:
    text = _TS.read_text(encoding="utf-8")
    match = re.search(rf"export type {name}\s*=\s*(.*?);", text, flags=re.DOTALL)
    assert match is not None, f"falta union TS {name}"
    return set(re.findall(r'"([a-z][a-z0-9_.]+)"', match.group(1)))


def _ts_const(text: str, name: str) -> Any:
    """Valor de una constante TS literal (string con comillas dobles o numero)."""

    match = re.search(rf"export const {name}\s*=\s*([^;]+);", text)
    assert match is not None, f"falta constante TS {name}"
    return json.loads(match.group(1).strip())


def test_typescript_identity_unions_and_limits_match_contract_json():
    """El integrador no tiene excepcion para el espejo: version, uniones y limites salen del JSON."""

    contract = _contract()
    text = _TS.read_text(encoding="utf-8")

    assert set(contract["request_types"]) == protocol.REQUEST_TYPES
    assert set(contract["event_types"]) == protocol.EVENT_TYPES
    assert _ts_const(text, "CONTRACT_NAME") == contract["contract"]
    assert _ts_const(text, "PROTOCOL_VERSION") == contract["protocol_version"]
    assert _ts_union("RequestType") == set(contract["request_types"])
    assert _ts_union("EventType") == set(contract["event_types"])
    enums = contract["enums"]
    assert _ts_union("RuntimeStatus") == set(enums["runtime_statuses"])
    assert _ts_union("TurnStatus") == set(enums["turn_statuses"])
    assert _ts_union("ApprovalKind") | _ts_union("CloudApprovalKind") == set(enums["approval_kinds"])
    limits = contract["limits"]
    assert _ts_const(text, "MAX_ATTACHMENT_IDS") == limits["max_attachment_ids"]
    assert _ts_const(text, "MAX_PARALLELISM") == limits["max_parallelism"]
    max_conversation_id = _ts_const(text, "MAX_CONVERSATION_ID_LENGTH")
    assert re.fullmatch(contract["patterns"]["conversation_id"], "a" * max_conversation_id)
    assert re.fullmatch(contract["patterns"]["conversation_id"], "a" * (max_conversation_id + 1)) is None


def test_typescript_wire_shapes_match_contract_json():
    contract = _contract()
    text = _TS.read_text(encoding="utf-8")

    expected_by_literal: dict[str, list[tuple[str, ...]]] = {}
    for section in ("requests", "events"):
        for wire_type, entry in contract[section].items():
            expected_by_literal.setdefault(wire_type, []).append(tuple(sorted(entry["fields"])))
    assert set(expected_by_literal) == protocol.REQUEST_TYPES | protocol.EVENT_TYPES
    # 'status' es request y evento: una interface TS por direccion, cada una con su shape.
    assert len(expected_by_literal["status"]) == 2
    for wire_type, expected in sorted(expected_by_literal.items()):
        actual = sorted(tuple(sorted(_ts_top_level_fields(body))) for body in _ts_shapes(text, wire_type))
        assert actual == sorted(expected), (
            f"shape TS distinto para {wire_type}: TS={actual} contrato={sorted(expected)}"
        )

    for section in ("requests", "events"):
        for wire_type, entry in contract[section].items():
            typed = entry.get("types", {})
            if not typed:
                continue
            body = _ts_shape_with_fields(text, wire_type, set(entry["fields"]))
            for field, signature in typed.items():
                assert _ts_field_signature(body, field) == (
                    signature["optional"],
                    signature["type"],
                ), f"firma TS distinta para {wire_type}.{field}"


def test_typescript_public_dtos_match_contract_json():
    dtos = _contract()["dtos"]
    text = _TS.read_text(encoding="utf-8")
    bodies = _ts_interface_bodies(text)
    for name in ("TurnDetails", "TurnLayer", "ToolCallDetails", "ApprovalItem"):
        entry = dtos[name]
        prefix = re.search(rf"export interface {name}\s*[^{{]*{{", text)
        assert prefix is not None, f"falta DTO {name}"
        body = _ts_interface_bodies(text[prefix.start() :])[0]
        assert _ts_top_level_fields(body) == set(entry["fields"])
        for field, signature in entry.get("types", {}).items():
            assert _ts_field_signature(body, field) == (signature["optional"], signature["type"]), (
                f"drift {name}.{field}"
            )

    stage_item_shapes = [
        body
        for body in bodies
        if "source_path:" in body and '"picker"' in body and '"drop"' in body and '"clipboard"' in body
    ]
    assert len(stage_item_shapes) == 1, "falta shape unico AttachmentStageItem"
    assert _ts_top_level_fields(stage_item_shapes[0]) == set(dtos["AttachmentStageItem"]["fields"])

    attachment_ref_shapes = [
        body for body in bodies if {"attachment_id", "conversation_id", "created_at"} <= _ts_top_level_fields(body)
    ]
    assert len(attachment_ref_shapes) == 1, "falta shape unico AttachmentRef publico"
    attachment_ref = dtos["AttachmentRef"]
    attachment_ref_body = attachment_ref_shapes[0]
    assert _ts_top_level_fields(attachment_ref_body) == set(attachment_ref["fields"])
    # Cada campo del unico DTO de adjuntos del renderer esta tipado y es obligatorio.
    assert set(attachment_ref["types"]) == set(attachment_ref["fields"])
    for field, signature in attachment_ref["types"].items():
        assert signature["optional"] is False, f"AttachmentRef.{field} no puede ser optional"
        assert _ts_field_signature(attachment_ref_body, field) == (
            False,
            signature["type"],
        ), f"firma TS distinta para AttachmentRef.{field}"
    assert "attachment_refs" in text


def _ts_shape_with_fields(text: str, wire_type: str, fields: set[str]) -> str:
    for body in _ts_shapes(text, wire_type):
        if _ts_top_level_fields(body) == fields:
            return body
    raise AssertionError(f"falta interface TS para {wire_type} con campos {sorted(fields)}")


def _ts_shapes(text: str, wire_type: str) -> list[str]:
    literal = f'type: "{wire_type}";'
    return [body for body in _ts_interface_bodies(text) if literal in body]


def _ts_interface_bodies(text: str) -> list[str]:
    bodies: list[str] = []
    for match in re.finditer(r"export interface\s+\w+[^\{]*\{", text):
        start = match.end()
        depth = 1
        index = start
        while index < len(text) and depth:
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
            index += 1
        assert depth == 0, "interface TS sin cierre"
        bodies.append(text[start : index - 1])
    return bodies


def _ts_top_level_fields(body: str) -> set[str]:
    fields: set[str] = set()
    depth = 0
    for line in body.splitlines():
        if depth == 0:
            match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\??\s*:", line)
            if match is not None:
                fields.add(match.group(1))
        depth += line.count("{") - line.count("}")
    return fields


def _ts_field_signature(body: str, field: str) -> tuple[bool, str]:
    """Devuelve (optional, tipo) para un campo top-level de una interface."""

    depth = 0
    for line in body.splitlines():
        if depth == 0:
            match = re.match(
                rf"\s*{re.escape(field)}(?P<optional>\?)?\s*:\s*(?P<type>[^;]+);",
                line,
            )
            if match is not None:
                normalized_type = re.sub(r"\s+", " ", match.group("type").strip())
                return match.group("optional") is not None, normalized_type
        depth += line.count("{") - line.count("}")
    raise AssertionError(f"falta campo TS {field}")


def test_typescript_mission_modes_and_features_come_from_the_contract():
    """MissionMode vive una vez en el espejo TS y los consumidores no lo duplican a mano."""

    contract = _contract()
    text = _TS.read_text(encoding="utf-8")
    from nexo.mission_mode import MissionMode

    assert contract["enums"]["mission_modes"] == [mode.value for mode in MissionMode]
    assert contract["ready_capabilities"]["announced_features"] == protocol.ANNOUNCED_FEATURES
    match = re.search(r"export const MISSION_MODES\s*=\s*\[([^\]]+)\]", text)
    assert match is not None, "falta MISSION_MODES en protocol.ts"
    assert json.loads(f"[{match.group(1)}]") == contract["enums"]["mission_modes"]
    literal = '"EXPLORE", "PLAN"'
    for relative in ("main/ipc.ts", "main/ndjson.ts"):
        source = (_ROOT / "desktop" / "src" / relative).read_text(encoding="utf-8")
        assert literal not in source, f"{relative} duplica los valores de MissionMode"


def test_bridge_ready_announces_exactly_the_contract_features():
    assert {"turn_outcome", "turn_details", "mission_mode", "mission_mode_limits", "turn_routing"} == set(
        protocol.ANNOUNCED_FEATURES
    )
    source = (_ROOT / "nexo" / "bridge" / "multiplexer.py").read_text(encoding="utf-8")
    assert "**protocol.ANNOUNCED_FEATURES" in source
    session = (_ROOT / "nexo" / "bridge" / "session.py").read_text(encoding="utf-8")
    assert "**protocol.ANNOUNCED_FEATURES" in session


def test_turn_layer_codes_come_from_the_contract():
    """NEXO-2a4.42: los codes de capa salen de protocol.py y nadie los copia a mano."""

    contract = _contract()
    assert contract["enums"]["turn_layer_codes"] == list(protocol.TURN_LAYER_CODES)
    source = (_ROOT / "nexo" / "bridge" / "turn_details.py").read_text(encoding="utf-8")
    emitted = set(re.findall(r'"code":\s*"([a-z_]+)"', source))
    assert emitted == set(protocol.TURN_LAYER_CODES), "turn_details emite codes fuera de protocol.TURN_LAYER_CODES"
    text = _TS.read_text(encoding="utf-8")
    match = re.search(r"export const TURN_LAYER_CODES\s*=\s*\[([^\]]+)\]", text)
    assert match is not None, "falta TURN_LAYER_CODES en protocol.ts"
    assert json.loads(f"[{match.group(1)}]") == contract["enums"]["turn_layer_codes"]
    literal = '"instructions"'
    for relative in ("main/ndjson.ts", "renderer/layers/layersModel.ts"):
        consumer = (_ROOT / "desktop" / "src" / relative).read_text(encoding="utf-8")
        assert literal not in consumer, f"{relative} duplica los codes de capa"


def test_contract_doc_states_the_current_protocol_version():
    doc = _DOC.read_text(encoding="utf-8")
    assert "exige 0.5.0" not in doc
    assert f"exige {protocol.PROTOCOL_VERSION}" in doc
    doc_en = _DOC_EN.read_text(encoding="utf-8")
    assert f"requires {protocol.PROTOCOL_VERSION}" in doc_en
