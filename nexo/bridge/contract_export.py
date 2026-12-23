"""Exporta el contrato ``nexo.desktop_bridge`` a un JSON versionado y commiteado.

Python es la fuente unica: ``protocol.py`` aporta identidad, tipos de request y
evento, enums y limites; ``contract_fields.py`` aporta la forma de cada mensaje.
El JSON (``docs/contracts/desktop-bridge.contract.json``) lo consumen el drift
test de pytest y el test vitest del espejo TypeScript. Nunca se edita a mano.

Uso desde el arbol fuente::

    python -m nexo.bridge.contract_export            # imprime el JSON
    python -m nexo.bridge.contract_export --check    # exit 1 si esta desactualizado
    python -m nexo.bridge.contract_export --write    # regenera el archivo
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

import nexo.bridge.contract_fields as contract_fields
import nexo.bridge.protocol as protocol
from nexo.cloud_license_gate import CLOUD_LICENSE_BLOCKER
from nexo.mission_mode import MissionMode
from nexo.model_routing_trace import CLOUD_DATA_CATEGORIES, CLOUD_ROUTING_STATUSES
from nexo.turn_modes import TURN_MODE_CONTROLS, TURN_MODES

# Version del FORMATO de este JSON, independiente de PROTOCOL_VERSION: sube solo
# si cambia la estructura del archivo, no cuando cambia el protocolo wire.
CONTRACT_SCHEMA_VERSION = 1
CONTRACT_PATH = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "desktop-bridge.contract.json"
REGENERATE_COMMAND = "python -m nexo.bridge.contract_export --write"


def build_contract() -> dict[str, Any]:
    """Construye el contrato como dict JSON-serializable con orden determinista."""

    return {
        "$comment": "Generado desde Python; no editar a mano. Ver docs/contracts/desktop-bridge.md.",
        "schema_version": CONTRACT_SCHEMA_VERSION,
        "contract": protocol.CONTRACT_NAME,
        "protocol_version": protocol.PROTOCOL_VERSION,
        "ready_capabilities": {
            "fields": sorted(contract_fields.READY_CAPABILITIES_FIELDS),
            "core_fields": sorted(contract_fields.READY_CORE_FIELDS),
            "feature_versions": "positive_integer",
            "announced_features": dict(sorted(protocol.ANNOUNCED_FEATURES.items())),
        },
        "request_types": sorted(protocol.REQUEST_TYPES),
        "global_request_types": sorted(protocol.GLOBAL_REQUEST_TYPES),
        "event_types": sorted(protocol.EVENT_TYPES),
        "enums": {
            "approval_kinds": sorted(protocol.APPROVAL_KINDS),
            "mission_modes": [mode.value for mode in MissionMode],
            "response_modes": list(TURN_MODES),
            "response_mode_controls": list(TURN_MODE_CONTROLS),
            "cloud_data_categories": list(CLOUD_DATA_CATEGORIES),
            "cloud_routing_statuses": list(CLOUD_ROUTING_STATUSES),
            "model_blocker_codes": [CLOUD_LICENSE_BLOCKER],
            "turn_layer_codes": list(protocol.TURN_LAYER_CODES),
            "runtime_statuses": sorted(protocol.RUNTIME_STATUSES),
            "turn_statuses": sorted(
                {protocol.TURN_OK, protocol.TURN_ERROR, protocol.TURN_AWAITING_APPROVAL, protocol.TURN_CANCELLED}
            ),
        },
        # Los limites privados de protocol.py se exportan tal cual: el contrato
        # publica el valor que los validadores aplican, sin duplicarlo.
        "limits": {
            "min_parallelism": protocol.MIN_PARALLELISM,
            "max_parallelism": protocol.MAX_PARALLELISM,
            "default_parallelism": protocol.DEFAULT_PARALLELISM,
            "max_attachment_ids": protocol._MAX_ATTACHMENT_IDS,
            "max_attachment_id_chars": protocol._MAX_ATTACHMENT_ID_CHARS,
            "max_attachment_stage_items": protocol.MAX_ATTACHMENT_STAGE_ITEMS,
            "max_thumbnail_bytes": protocol.MAX_THUMBNAIL_BYTES,
        },
        "patterns": {
            "conversation_id": protocol._CONVERSATION_ID_RE.pattern,
            "operation_id": protocol._OPERATION_ID_RE.pattern,
            "credential_name": protocol._CREDENTIAL_NAME_RE.pattern,
        },
        "requests": _shapes(
            "requests",
            protocol.REQUEST_TYPES,
            contract_fields.REQUEST_FIELDS,
            contract_fields.REQUEST_SIGNATURES,
        ),
        "events": _shapes(
            "events",
            protocol.EVENT_TYPES,
            contract_fields.EVENT_FIELDS,
            contract_fields.EVENT_SIGNATURES,
        ),
        "dtos": _shapes(
            "dtos",
            contract_fields.DTO_FIELDS.keys(),
            contract_fields.DTO_FIELDS,
            contract_fields.DTO_SIGNATURES,
        ),
    }


def _shapes(
    section: str,
    expected: Collection[str],
    fields: Mapping[str, frozenset[str]],
    signatures: Mapping[str, Mapping[str, contract_fields.FieldSignature]],
) -> dict[str, Any]:
    """Serializa una tabla de shapes; falla cerrado si no cuadra con protocol.py."""

    if set(fields) != set(expected):
        missing = sorted(set(expected) - set(fields))
        extra = sorted(set(fields) - set(expected))
        raise ValueError(f"{section}: tabla de campos desalineada (faltan {missing}, sobran {extra})")
    undeclared = sorted(
        f"{name}.{field}" for name, typed in signatures.items() for field in typed if field not in fields.get(name, ())
    )
    if undeclared:
        raise ValueError(f"{section}: firmas para campos no declarados: {undeclared}")
    result: dict[str, Any] = {}
    for name in sorted(fields):
        entry: dict[str, Any] = {"fields": sorted(fields[name])}
        typed = signatures.get(name)
        if typed:
            entry["types"] = {
                field: {"optional": optional, "type": ts_type} for field, (optional, ts_type) in sorted(typed.items())
            }
        result[name] = entry
    return result


def render_contract() -> str:
    """Texto canonico del JSON (ASCII, indentado, salto de linea final)."""

    return json.dumps(build_contract(), indent=2) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m nexo.bridge.contract_export",
        description="Renderiza el contrato JSON del bridge de escritorio desde protocol.py.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="regenera el archivo del contrato")
    mode.add_argument("--check", action="store_true", help="falla si el archivo no coincide con un render fresco")
    parser.add_argument("--path", type=Path, default=CONTRACT_PATH, help="ruta del JSON (por defecto, la del repo)")
    args = parser.parse_args(argv)
    rendered = render_contract()
    path: Path = args.path
    if args.write:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"Contrato escrito: {path}")
        return 0
    if args.check:
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if current != rendered:
            print(f"Contrato desactualizado o ausente: {path}. Regenera con: {REGENERATE_COMMAND}", file=sys.stderr)
            return 1
        print(f"Contrato al dia: {path}")
        return 0
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":  # pragma: no cover - el CLI real se ejercita por subprocess en tests
    raise SystemExit(main())
