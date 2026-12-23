"""Regresion I15: el contrato HTTP declara las rutas que los consumidores usan.

Antes, rutas activas como /missions/<id>/timeline y /missions/<id>/report (usadas
por la extension VS Code) no figuraban en HTTP_STABLE_ENDPOINTS. Estas pruebas fijan
que esas rutas esten declaradas y que exista un catalogo unico (estable + interno).
"""

from __future__ import annotations

import re
from pathlib import Path

from nexo.http_contracts import (
    GRAPH_CONTRACT_NAME,
    GRAPH_CONTRACT_VERSION,
    HTTP_CONTRACT_NAME,
    HTTP_CONTRACT_VERSION,
    HTTP_INTERNAL_ENDPOINTS,
    HTTP_STABLE_ENDPOINTS,
    declared_route_templates,
)

ROUTED_STATUS_GET_PATHS = frozenset(
    {
        "/health",
        "/capabilities",
        "/workspace",
        "/diagnostics",
        "/models",
        "/models/status",
        "/models/providers",
        "/models/selection",
        "/security/policy",
        "/license/status",
        "/license/activation",
        "/plugins",
        "/skills",
        "/extras",
        "/worktrees",
        "/dream/status",
        "/dream-status",
        "/web/audit",
        "/web-audit",
        "/status",
        "/metrics",
        "/dashboard/observability",
        "/dashboard/run-tree",
        "/dashboard/data",
        "/dashboard",
        "/graph-status",
        "/graph/impact",
        "/graph/subgraph",
    }
)


# El contrato es bilingue: la version en ingles debe declarar lo mismo que la espanola.
LOCAL_HTTP_DOCS = (
    Path("docs/contracts/local-http.md"),
    Path("docs/contracts/local-http.en.md"),
)


def _stable_paths() -> set[tuple[str, str]]:
    return {(str(e["method"]), str(e["path"])) for e in HTTP_STABLE_ENDPOINTS}


def _local_http_docs() -> list[str]:
    return [doc.read_text(encoding="utf-8") for doc in LOCAL_HTTP_DOCS]


def test_vscode_mission_routes_are_stable() -> None:
    stable = _stable_paths()
    assert ("GET", "/missions/<id>/timeline") in stable
    assert ("GET", "/missions/<id>/report") in stable


def test_context_routes_are_documented_in_local_http_contract() -> None:
    stable = _stable_paths()
    for route in (
        ("GET", "/context/capabilities"),
        ("GET", "/context/items"),
        ("POST", "/context/items"),
        ("POST", "/context/items/<id>/delete"),
    ):
        assert route in stable
        for doc in _local_http_docs():
            assert f"| {route[0]} | `{route[1]}` | context |" in doc


def test_license_routes_are_stable_and_documented() -> None:
    stable = _stable_paths()
    for route in (
        ("GET", "/license/status"),
        ("GET", "/license/activation"),
        ("POST", "/license/import"),
        ("POST", "/license/clear"),
    ):
        assert route in stable
        for doc in _local_http_docs():
            assert f"| {route[0]} | `{route[1]}` | license |" in doc


def test_plugin_catalog_route_is_stable_and_documented() -> None:
    stable = _stable_paths()
    route = ("GET", "/plugins")
    assert route in stable
    for doc in _local_http_docs():
        assert f"| {route[0]} | `{route[1]}` | plugins |" in doc


def test_worktrees_route_is_stable_and_documented() -> None:
    stable = _stable_paths()
    route = ("GET", "/worktrees")
    assert route in stable
    for doc in _local_http_docs():
        assert f"| {route[0]} | `{route[1]}` | git |" in doc


def test_every_declared_endpoint_is_documented_in_both_languages() -> None:
    for name, doc in zip(LOCAL_HTTP_DOCS, _local_http_docs()):
        missing_rows = sorted(
            (str(e["method"]), str(e["path"]))
            for e in HTTP_STABLE_ENDPOINTS
            if f"| {e['method']} | `{e['path']}` |" not in doc
        )
        missing_internal = sorted(str(e["path"]) for e in HTTP_INTERNAL_ENDPOINTS if f"`{e['path']}`" not in doc)
        assert not missing_rows, f"{name}: rutas estables sin fila: {missing_rows}"
        assert not missing_internal, f"{name}: rutas internas sin documentar: {missing_internal}"


def test_declared_templates_union_includes_internal_and_stable() -> None:
    declared = declared_route_templates()
    # Estables
    assert ("GET", "/health") in declared
    assert ("POST", "/approvals/<id>/approve") in declared
    # Internas/auxiliares ahora declaradas (antes drift silencioso)
    assert ("GET", "/status") in declared
    assert ("GET", "/console") in declared
    assert ("GET", "/reports/<job>/<file>") in declared
    assert ("GET", "/missions/<id>/events") in declared
    assert ("GET", "/dream-status") in declared
    assert ("GET", "/web-audit") in declared


def test_status_dispatcher_paths_are_declared() -> None:
    declared_paths = {path for _, path in declared_route_templates()}
    missing = sorted(ROUTED_STATUS_GET_PATHS - declared_paths)
    assert missing == []


def test_no_duplicate_route_templates() -> None:
    declared = declared_route_templates()
    combined = [(str(e["method"]), str(e["path"])) for e in (*HTTP_STABLE_ENDPOINTS, *HTTP_INTERNAL_ENDPOINTS)]
    # Las rutas declaradas no se repiten entre estables e internas.
    assert len(combined) == len(set(combined))
    # El union tiene al menos tantas entradas como las declaradas.
    assert len(declared) >= len(set(combined))


# Convencion documentada en docs/contracts/local-http.md: namespace nexo.<dominio>
# y version semantica MAJOR.MINOR.PATCH. nexo.graph sigue la misma politica que
# nexo.local_http (aditiva; bump al cambiar el significado de un campo estable).
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_CONTRACT_NAME_RE = re.compile(r"^nexo\.[a-z][a-z0-9_]*$")


def test_graph_contract_follows_local_http_semver_convention() -> None:
    # local_http es el contrato de referencia: fija la convencion.
    assert _CONTRACT_NAME_RE.match(HTTP_CONTRACT_NAME), HTTP_CONTRACT_NAME
    assert _SEMVER_RE.match(HTTP_CONTRACT_VERSION), HTTP_CONTRACT_VERSION
    # nexo.graph debe respetar la MISMA convencion de nombre y versionado.
    assert _CONTRACT_NAME_RE.match(GRAPH_CONTRACT_NAME), GRAPH_CONTRACT_NAME
    assert _SEMVER_RE.match(GRAPH_CONTRACT_VERSION), GRAPH_CONTRACT_VERSION
    # Ambos contratos comparten el namespace raiz 'nexo'.
    assert HTTP_CONTRACT_NAME.split(".")[0] == GRAPH_CONTRACT_NAME.split(".")[0] == "nexo"
