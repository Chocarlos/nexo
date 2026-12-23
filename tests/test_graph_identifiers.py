"""Identificadores del grafo: ids y rutas son claves de busqueda y no se mutilan (NEXO-4pb.10).

El QA sobre el repositorio real encontro 28 ids duplicados en el snapshot: ``redact_sensitive_text`` convertia
cualquier palabra larga en ``[REDACTED_TOKEN]``, de modo que ``tests/test_..._largo_uno.py`` y
``tests/test_..._largo_dos.py`` pasaban a ser el MISMO id y el renderer rechazaba el grafo entero.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexo.bridge.graph_answers import answer_for_engine
from nexo.bridge.graph_service import snapshot_for_engine
from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig
from nexo.http_handlers.graph_payloads import safe_graph_edge, safe_graph_identifier, safe_graph_node, safe_path_list
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager
from nexo.redaction import redact_known_secrets, redact_sensitive_text

LONG_ONE = "tests/test_bridge_attachment_extraction_update_with_a_very_long_name_one.py"
LONG_TWO = "tests/test_bridge_attachment_extraction_update_with_a_very_long_name_two.py"
PROJECT = {
    "feature.py": "def feature():\n    return 1\n",
    LONG_ONE: "import feature\n\n\ndef test_one():\n    assert feature.feature() == 1\n",
    LONG_TWO: "import feature\n\n\ndef test_two():\n    assert feature.feature() == 1\n",
}


@pytest.fixture
def engine(tmp_path: Path) -> Any:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    for relative, text in PROJECT.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    context = ProjectContextManager(root, ".nexo_data")
    inventory = ProjectInventory(
        project_context=context, index_file=context.profile.data_dir / "index.json", max_file_chars=100_000
    )
    inventory.refresh()
    graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inventory)
    graph.build_from_inventory()
    return SimpleNamespace(code_graph=graph, inventory=inventory, project_context=context, close=lambda: None)


def test_the_generic_redaction_really_mangles_long_names_which_is_why_the_graph_has_its_own() -> None:
    assert "[REDACTED_TOKEN]" in redact_sensitive_text(LONG_ONE)
    assert redact_sensitive_text(LONG_ONE) == redact_sensitive_text(LONG_TWO)  # el colapso que rompia el grafo


class TestSnapshotIdentifiers:
    def test_long_file_names_survive_and_stay_distinct(self, engine: Any) -> None:
        snapshot = snapshot_for_engine(engine)
        nodes = snapshot["nodes"]
        ids = [node["id"] for node in nodes]  # type: ignore[index]
        paths = {node["path"] for node in nodes}  # type: ignore[union-attr]
        assert len(ids) == len(set(ids)), "ids duplicados: el renderer rechaza el grafo"
        assert {LONG_ONE, LONG_TWO} <= paths
        assert not any("[REDACTED" in text for text in ids + sorted(paths))
        names = {node["name"] for node in nodes}  # type: ignore[union-attr]
        assert "test_bridge_attachment_extraction_update_with_a_very_long_name_one.py" in names

    def test_every_edge_endpoint_still_resolves_to_a_node(self, engine: Any) -> None:
        snapshot = snapshot_for_engine(engine)
        ids = {node["id"] for node in snapshot["nodes"]}  # type: ignore[union-attr]
        edges = snapshot["edges"]
        assert edges
        assert all(edge["src"] in ids and edge["dst"] in ids for edge in edges)  # type: ignore[index]

    def test_impact_and_dependents_report_the_real_names(self, engine: Any) -> None:
        answer = answer_for_engine(engine, "quien depende de feature.py")
        assert answer["kind"] == "impact"
        assert LONG_ONE in answer["nodeIds"] and LONG_TWO in answer["nodeIds"]  # type: ignore[operator]
        assert "[REDACTED" not in answer["text"]  # type: ignore[operator]
        tests = answer_for_engine(engine, "tests de feature.py")
        assert tests["values"]["tests"] == 2  # type: ignore[index]
        assert LONG_ONE in tests["values"]["list"] and LONG_TWO in tests["values"]["list"]  # type: ignore[index,operator]

    def test_a_question_naming_the_long_file_finds_it_by_its_real_name(self, engine: Any) -> None:
        answer = answer_for_engine(engine, f"que importa {LONG_ONE}")
        assert answer["kind"] == "dependencies"
        assert answer["nodeIds"][0] == LONG_ONE  # type: ignore[index]
        assert answer["values"]["list"] == "feature.py"  # type: ignore[index]


class TestRecognizableSecretsAreStillRedacted:
    @pytest.mark.parametrize(
        "secret",
        [
            "sk-abcdefghijklmnop1234",
            "ghp_abcdefghijklmnop1234",
            "AKIAABCDEFGHIJKLMNOP",
            "eyJhbGciOiJIUzI1NiIs.eyJzdWIiOiIxMjM0NTY3.abcdefghijklmnopqrs",
        ],
    )
    def test_provider_keys_in_a_name_are_redacted(self, secret: str) -> None:
        for value in (f"src/{secret}.py", f"src/{secret}.py::main"):
            assert secret not in safe_graph_identifier(value)
            assert "[REDACTED" in safe_graph_identifier(value)

    def test_assignments_and_connection_strings_are_redacted(self) -> None:
        assert "hunter2" not in safe_graph_identifier("config/password=hunter2.py")
        assert "pa55word" not in safe_graph_identifier("db/postgres://user:pa55word@host/x.py")

    def test_unusual_characters_fall_back_to_the_full_redaction(self) -> None:
        assert safe_graph_identifier("a\x00b") == redact_sensitive_text("a\x00b", 300)
        assert safe_graph_identifier('quote"d/' + "x" * 40) == redact_sensitive_text('quote"d/' + "x" * 40, 300)
        long_name = "d/" + "a" * 400
        assert safe_graph_identifier(long_name, 300) == redact_sensitive_text(long_name, 300)

    def test_ordinary_paths_and_symbol_ids_are_untouched(self) -> None:
        for value in (
            "nexo/bridge/multiplexer.py",
            "nexo/x.py::Clase.metodo",
            "tests/test_a.py::test_caso[param-1]",
            "docs/guia v2/leeme.md",
            "Ñandú/ruta.py",
        ):
            assert safe_graph_identifier(value) == value
        assert safe_graph_identifier(None) == "" and safe_graph_identifier("") == ""

    def test_node_edge_and_path_list_helpers_use_it(self) -> None:
        node = SimpleNamespace(
            id=LONG_ONE, kind="test", path=LONG_ONE, name=LONG_ONE.rsplit("/", 1)[-1], lineno=1, risk_score=0.0
        )
        row = safe_graph_node(node)
        assert row["id"] == LONG_ONE and row["path"] == LONG_ONE and "[REDACTED" not in str(row["name"])
        edge = safe_graph_edge(SimpleNamespace(src=LONG_ONE, dst=LONG_TWO, kind="imports", confidence=1.0))
        assert (edge["src"], edge["dst"]) == (LONG_ONE, LONG_TWO)
        assert safe_path_list([LONG_ONE, LONG_TWO], cap=5) == [LONG_ONE, LONG_TWO]


class TestRedactKnownSecrets:
    def test_it_is_redact_sensitive_text_without_the_entropy_heuristic(self) -> None:
        assert (
            redact_known_secrets("password=hunter2 sk-abcdefghijklmnop1234") == "password=[REDACTED] [REDACTED_API_KEY]"
        )
        assert redact_known_secrets("una_palabra_larguisima_" * 5) == "una_palabra_larguisima_" * 5
        assert "[REDACTED_TOKEN]" in redact_sensitive_text("una_palabra_larguisima_" * 5)

    def test_it_truncates_like_the_original(self) -> None:
        assert redact_known_secrets("x" * 50, 10) == "x" * 10 + "\n[contenido truncado]"
        assert redact_known_secrets(None) == ""
