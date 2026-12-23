"""Paridad medible sin importar Textual ni arrancar el runtime.

Solo cuentan argumentos de envio, no comentarios, eventos ni cadenas sueltas.
Los llamadores deben usar literales o constantes REQ_* importadas del protocolo;
un tipo dinamico en send/request exige ampliar este detector antes de integrarlo.
handle(dict) cubre el handshake; handle(request) es el transporte de la cola.
"""

from __future__ import annotations

import ast
import json
from collections import Counter
from pathlib import Path
from typing import TypedDict, cast

import pytest

from nexo.terminal.parity import BRIDGE_PARITY

_ROOT = Path(__file__).resolve().parents[1]
_CONTRACT = _ROOT / "docs" / "contracts" / "desktop-bridge.contract.json"
_TERMINAL = _ROOT / "nexo" / "terminal"
_PHASE_BEADS = {f"F{phase}": f"NEXO-7d6.{phase + 1}" for phase in range(1, 9)}
_APPROVED_EXEMPTIONS = frozenset(
    {
        "attachment.open",
        "attachment.reveal",
        "attachment.thumbnail",
        "search.cancel",
    }
)


class _Contract(TypedDict):
    request_types: list[str]
    requests: dict[str, object]


def _contract() -> _Contract:
    # Mismo cargador UTF-8 del JSON commiteado que test_bridge_contract_drift.
    return cast(_Contract, json.loads(_CONTRACT.read_text(encoding="utf-8")))


def _protocol_constants() -> dict[str, str]:
    # Leer AST evita importar nexo.bridge.__init__, que ensambla el runtime.
    tree = ast.parse((_ROOT / "nexo" / "bridge" / "protocol.py").read_text(encoding="utf-8"))
    return {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id.startswith("REQ_")
    }


_PROTOCOL_CONSTANTS = _protocol_constants()


def _protocol_imports(tree: ast.Module) -> tuple[set[str], dict[str, str]]:
    modules: set[str] = set()
    constants: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "nexo.bridge.protocol":
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if node.module == "nexo.bridge" and alias.name == "protocol":
                    modules.add(alias.asname or alias.name)
                elif node.module == "nexo.bridge.protocol" and alias.name.startswith("REQ_"):
                    value = _PROTOCOL_CONSTANTS.get(alias.name)
                    if isinstance(value, str):
                        constants[alias.asname or alias.name] = value
    return modules, constants


def _request_type(node: ast.expr, modules: set[str], constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.Attribute) and node.attr.startswith("REQ_") and ast.unparse(node.value) in modules:
        value = _PROTOCOL_CONSTANTS.get(node.attr)
        return value if isinstance(value, str) else None
    if isinstance(node, ast.Dict):
        for key, value_node in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and key.value == "type":
                return _request_type(value_node, modules, constants)
    return None


def _request_calls(source: str) -> set[str]:
    tree = ast.parse(source)
    modules, constants = _protocol_imports(tree)
    used: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        method = node.func.attr
        if method not in {"send", "request", "handle"}:
            continue
        argument = node.args[0] if node.args else None
        if argument is None:
            argument = next(
                (kw.value for kw in node.keywords if kw.arg in {"request_type", "type", "request", "payload"}),
                None,
            )
        # El multiplexer recibe tambien el objeto opaco de la cola, ya contado
        # en send. No es un nuevo llamador de una operacion concreta.
        if method == "handle" and not isinstance(argument, ast.Dict):
            continue
        request_type = _request_type(argument, modules, constants) if argument is not None else None
        assert request_type is not None, (
            f"tipo de request no resoluble en linea {node.lineno}: {ast.unparse(node)}; "
            "usar literal/REQ_* o ampliar el detector de paridad"
        )
        used.add(request_type)
    return used


def test_registry_matches_every_contract_request_exactly_once() -> None:
    contract = _contract()
    expected = set(contract["request_types"])
    assert expected == set(contract["requests"]), "request_types y requests no coinciden en el contrato"
    counts = Counter(entry.request_type for entry in BRIDGE_PARITY)
    duplicates = sorted(request for request, count in counts.items() if count != 1)
    assert not duplicates, f"requests duplicados en el registro: {duplicates}"
    actual = set(counts)
    assert actual == expected, (
        f"paridad sin clasificar: {sorted(expected - actual)}; entradas obsoletas: {sorted(actual - expected)}"
    )


def test_registry_status_matches_terminal_request_callers() -> None:
    used: dict[str, list[str]] = {}
    for path in sorted(_TERMINAL.rglob("*.py")):
        if path == _TERMINAL / "parity.py":
            continue
        for request_type in _request_calls(path.read_text(encoding="utf-8")):
            used.setdefault(request_type, []).append(path.relative_to(_ROOT).as_posix())
    registered = {entry.request_type for entry in BRIDGE_PARITY}
    assert set(used) <= registered, f"llamadas sin registrar: {sorted(set(used) - registered)}"
    for entry in BRIDGE_PARITY:
        if entry.status == "implemented":
            assert entry.request_type in used, f"{entry.request_type}: implemented sin llamada en nexo/terminal/"
        else:
            assert entry.request_type not in used, (
                f"{entry.request_type}: {entry.status} ya tiene llamada en {used.get(entry.request_type)}; "
                "actualizar el registro a implemented"
            )


def test_registry_has_justified_exemptions_and_owned_plans() -> None:
    planned = [entry.request_type for entry in BRIDGE_PARITY if entry.status == "planned"]
    assert not planned, f"operaciones aun en planned al cierre F8: {planned}"
    exempt = {entry.request_type for entry in BRIDGE_PARITY if entry.status == "exempt"}
    assert exempt == _APPROVED_EXEMPTIONS, (
        f"exenciones no aprobadas: {sorted(exempt - _APPROVED_EXEMPTIONS)}; "
        f"exenciones aprobadas ausentes: {sorted(_APPROVED_EXEMPTIONS - exempt)}"
    )
    for entry in BRIDGE_PARITY:
        assert entry.status in {"implemented", "exempt"}, entry
        assert entry.phase == "" or entry.phase in _PHASE_BEADS, entry
        assert entry.note.strip(), f"{entry.request_type}: falta motivo o nota"


def test_parity_summary() -> None:
    counts = Counter(entry.status for entry in BRIDGE_PARITY)
    print(
        "Paridad TUI/bridge: "
        + ", ".join(f"{status}={counts[status]}" for status in ("implemented", "planned", "exempt"))
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('bridge.send("chat", text="hola")', {"chat"}),
        ('bridge.request(request_type="conversation.list")', {"conversation.list"}),
        ('bridge.request({"type": "mission.list"})', {"mission.list"}),
        ('bridge.send(type="approval.action")', {"approval.action"}),
        ("import nexo.bridge.protocol as p\nbridge.send(p.REQ_CANCEL)", {"cancel"}),
        ('from nexo.bridge import protocol as p\nmux.handle({"type": p.REQ_HELLO})', {"hello"}),
        ("from nexo.bridge.protocol import REQ_CHAT as CHAT\nbridge.send(CHAT)", {"chat"}),
        ("import nexo.bridge.protocol\nbridge.send(nexo.bridge.protocol.REQ_STATUS)", {"status"}),
        ('bridge.request(payload={"type": "review.get", "args": {"type": "chat"}})', {"review.get"}),
        ('"""bridge.send("chat")"""\n# bridge.send("cancel")\nlabel = "status"', set()),
        ('if event["type"] == "status":\n    notify("approval.list")', set()),
        ("import nexo.bridge.protocol as p\nunused = p.REQ_CHAT\nmux.handle(request)", set()),
    ],
)
def test_detector_counts_only_request_arguments(source: str, expected: set[str]) -> None:
    assert _request_calls(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "bridge.send(dynamic_type)",
        'bridge.request("mission." + operation)',
        "import nexo.bridge.protocol as p\nbridge.send(p.EVT_TURN_START)",
        "import unrelated as protocol\nbridge.send(protocol.REQ_CHAT)",
        'bridge.request({"args": {"type": "chat"}})',
    ],
)
def test_detector_rejects_unresolved_request_types(source: str) -> None:
    with pytest.raises(AssertionError, match="tipo de request no resoluble"):
        _request_calls(source)
