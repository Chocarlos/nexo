"""Q&A estructural del grafo y coste de los snapshots (NEXO-4pb.10, QA sobre el proyecto real).

El QA sobre el propio repositorio (14608 nodos) encontro que ``graph.ask`` tardaba ~2 s por pregunta y
``graph.get`` 3,6 s porque cada llamada recalculaba las comunidades; que "que importa X" devolvia los
dependientes de X (lo contrario); que no habia forma de preguntar por tests ni por los modulos mas
conectados; y que, al recortar a 2000 nodos, el snapshot dejaba fuera todo el proyecto desde la mitad
del alfabeto. Estas pruebas fijan el comportamiento corregido con un proyecto pequeno y determinista.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexo.bridge.graph_answers import answer_for_engine
from nexo.bridge.graph_service import snapshot_for_engine
from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig, NodeKind
from nexo.graphrag import GraphCommunityDetector
from nexo.http_handlers.graph_payloads import graph_communities_available, graph_status_payload
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager

PROJECT = {
    "a.py": "import dependency\nimport helper\n\n\ndef entry():\n    return dependency.value()\n",
    "b.py": "import a\nimport dependency\n\n\ndef main():\n    return a.entry()\n",
    "dependency.py": "def value():\n    return 1\n",
    "helper.py": "def util():\n    return 2\n",
    "lonely.py": "def alone():\n    return 3\n",
    "tests/test_a.py": "import a\n\n\ndef test_entry():\n    assert a.entry() == 1\n",
    "tests/test_dependency.py": "import dependency\n\n\ndef test_value():\n    assert dependency.value() == 1\n",
}


def _engine(root: Path, files: dict[str, str], *, graphrag: bool = False) -> Any:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    context = ProjectContextManager(root, ".nexo_data")
    inventory = ProjectInventory(
        project_context=context, index_file=context.profile.data_dir / "index.json", max_file_chars=100_000
    )
    inventory.refresh()
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        config=GraphConfig(backend_pref="dict", graphrag_enabled=graphrag),
        inventory=inventory,
    )
    graph.build_from_inventory()
    return SimpleNamespace(code_graph=graph, inventory=inventory, project_context=context, close=lambda: None)


@pytest.fixture
def engine(tmp_path: Path) -> Any:
    return _engine(tmp_path / "project", PROJECT)


def ask(engine: Any, question: str, **kwargs: Any) -> dict[str, Any]:
    result = answer_for_engine(engine, question, **kwargs)
    assert result["usesModel"] is False and result["source"] == "runtime"
    return result  # type: ignore[return-value]


def paths(answer: dict[str, Any]) -> set[str]:
    return {node_id.split("::")[0] for node_id in answer["nodeIds"]}


class TestDirectionOfDependencyQuestions:
    def test_who_depends_on_is_the_impact_with_dependents_and_tests(self, engine: Any) -> None:
        answer = ask(engine, "quien depende de dependency.py")
        assert answer["kind"] == "impact"
        # a.py, b.py y el test que lo importa: los tests tambien son dependientes.
        assert answer["values"]["dependents"] == 3
        assert {"a.py", "b.py"} <= paths(answer)

    @pytest.mark.parametrize(
        "question",
        [
            "que importa a.py",
            "¿Qué importa a.py?",
            "QUE IMPORTA a.py",
            "dependencias de a.py",
            "de que depende a.py",
            "what does a.py import",
            "imports of a.py",
        ],
    )
    def test_what_does_x_import_is_the_forward_dependencies_not_the_dependents(
        self, engine: Any, question: str
    ) -> None:
        answer = ask(engine, question)
        assert answer["kind"] == "dependencies", answer
        assert answer["values"]["dependencies"] == 2
        assert paths(answer) == {"a.py", "dependency.py", "helper.py"}
        assert "b.py" not in paths(answer)  # b.py depende de a.py: es dependiente, no dependencia
        assert answer["text"].startswith("a.py depende de 2 archivos")

    def test_the_two_directions_give_different_answers_for_the_same_file(self, engine: Any) -> None:
        forward = ask(engine, "que importa b.py")
        reverse = ask(engine, "quien depende de b.py")
        assert forward["kind"] == "dependencies" and reverse["kind"] == "impact"
        assert paths(forward) != paths(reverse)

    def test_a_file_without_dependencies_says_so(self, engine: Any) -> None:
        answer = ask(engine, "que importa lonely.py")
        assert answer["kind"] == "dependencies"
        assert answer["values"]["dependencies"] == 0
        assert "no depende de otros archivos" in answer["text"]

    def test_the_selected_node_is_used_when_the_question_names_none(self, engine: Any) -> None:
        graph = engine.code_graph
        selected = next(node for node in graph._nodes.values() if node.path == "b.py" and node.kind is NodeKind.MODULE)
        answer = ask(engine, "que importa", selected_id=selected.id)
        assert answer["kind"] == "dependencies"
        assert {"a.py", "dependency.py"} <= paths(answer)

    def test_plain_naming_a_file_still_answers_with_its_impact(self, engine: Any) -> None:
        assert ask(engine, "a.py")["kind"] == "impact"
        assert ask(engine, "impacto de a.py")["kind"] == "impact"


class TestTestsAndHubs:
    def test_tests_of_a_file_lists_them(self, engine: Any) -> None:
        answer = ask(engine, "tests de a.py")
        assert answer["kind"] == "tests"
        assert answer["values"]["tests"] == 1
        assert "tests/test_a.py" in answer["text"]
        assert "tests/test_a.py" in paths(answer)

    def test_a_file_without_tests_says_so(self, engine: Any) -> None:
        answer = ask(engine, "tests de lonely.py")
        assert answer["kind"] == "tests" and answer["values"]["tests"] == 0
        assert "no tiene tests asociados" in answer["text"]

    @pytest.mark.parametrize(
        "question",
        ["modulo mas conectado", "¿Cuáles son los módulos más conectados?", "hubs", "most connected modules"],
    )
    def test_most_connected_modules_are_ranked_and_exclude_tests(self, engine: Any, question: str) -> None:
        answer = ask(engine, question)
        assert answer["kind"] == "hubs", answer
        ranking = [item.rsplit(" (", 1)[0] for item in answer["values"]["list"].split(", ")]
        counts = [int(item.rsplit(" (", 1)[1].rstrip(")")) for item in answer["values"]["list"].split(", ")]
        assert answer["values"]["count"] == len(ranking)
        assert ranking[0] in {"a.py", "dependency.py"}
        assert all(not path.startswith("tests/") for path in ranking)
        assert "lonely.py" not in ranking  # sin relaciones con otros archivos
        assert counts == sorted(counts, reverse=True)

    def test_hub_ranking_matches_the_graph_primitive(self, engine: Any) -> None:
        top = engine.code_graph.top_connected(3)
        assert ask(engine, "hubs")["values"]["list"].startswith(f"{top[0][0].path} ({top[0][1]})")
        assert all(count > 0 for _, count in top)

    def test_a_hub_question_never_overrides_a_named_node(self, engine: Any) -> None:
        assert ask(engine, "a.py hubs")["kind"] != "hubs"

    def test_unknown_questions_keep_the_honest_fallback(self, engine: Any) -> None:
        answer = ask(engine, "como funciona la memoria")
        assert answer["kind"] == "node_missing"
        assert answer["text"] == "Indica una ruta o selecciona un nodo."

    def test_questions_do_not_leak_a_model_or_execution(self, engine: Any) -> None:
        for question in ("que importa a.py", "tests de a.py", "hubs", "a.py"):
            assert ask(engine, question)["usesModel"] is False


class TestUnavailableGraph:
    def test_no_graph_or_not_ready_is_reported_not_invented(self, tmp_path: Path) -> None:
        assert answer_for_engine(SimpleNamespace(code_graph=None), "hubs")["kind"] == "unavailable"
        empty = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"))
        assert answer_for_engine(SimpleNamespace(code_graph=empty), "que importa a.py")["kind"] == "unavailable"
        assert empty.top_connected() == []


@pytest.fixture
def detect_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    original = GraphCommunityDetector.detect

    def counted(self: GraphCommunityDetector, graph: object, **kwargs: Any) -> list[list[str]]:
        calls.append(1)
        return original(self, graph, **kwargs)

    monkeypatch.setattr(GraphCommunityDetector, "detect", counted)
    return calls


@pytest.fixture
def backend_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Ejecuciones reales del algoritmo de comunidades del backend (lo caro: Louvain tardaba ~5 s en el repo real)."""
    calls: list[int] = []
    original = DictGraphBackend.communities

    def counted(self: DictGraphBackend) -> list[list[str]]:
        calls.append(1)
        return original(self)

    monkeypatch.setattr(DictGraphBackend, "communities", counted)
    return calls


class TestCommunityCost:
    def test_the_backend_runs_once_per_version_even_when_status_and_snapshot_both_ask(
        self, engine: Any, backend_calls: list[int]
    ) -> None:
        graph = engine.code_graph
        assert graph.communities_supported() is True
        graph.export_snapshot()
        snapshot_for_engine(engine)
        graph_status_payload(graph)
        graph_status_payload(graph)
        assert len(backend_calls) == 1

    def test_availability_comes_from_the_graph_and_is_false_without_backend_support(
        self, engine: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unsupported(self: DictGraphBackend) -> list[list[str]]:
            raise NotImplementedError

        monkeypatch.setattr(DictGraphBackend, "communities", unsupported)
        graph = engine.code_graph
        assert graph.communities_supported() is False
        assert graph_communities_available(graph) is False
        # Sin soporte del backend el snapshot sigue ofreciendo comunidades por directorio, como antes.
        assert graph.export_snapshot()[2]["communities"]

    def test_a_structure_change_makes_the_backend_run_again(
        self, engine: Any, tmp_path: Path, backend_calls: list[int]
    ) -> None:
        graph = engine.code_graph
        graph.communities_supported()
        (tmp_path / "project" / "extra.py").write_text("import dependency\n", encoding="utf-8")
        engine.inventory.refresh()
        graph.update_files(["extra.py"])
        graph.communities_supported()
        graph.communities_supported()
        assert len(backend_calls) == 2

    def test_communities_are_computed_once_per_structure_version(self, engine: Any, detect_calls: list[int]) -> None:
        graph = engine.code_graph
        first = graph.export_snapshot()[2]["communities"]
        second = graph.export_snapshot()[2]["communities"]
        assert len(detect_calls) == 1
        assert first == second

    def test_snapshots_for_the_desktop_share_the_cache_too(self, engine: Any, detect_calls: list[int]) -> None:
        snapshot_for_engine(engine)
        snapshot_for_engine(engine)
        assert len(detect_calls) == 1

    def test_questions_never_pay_for_communities(self, engine: Any, detect_calls: list[int]) -> None:
        for question in (
            "que importa a.py",
            "quien depende de a.py",
            "tests de a.py",
            "hubs",
            "de a.py a dependency.py",
            "xyz",
        ):
            answer_for_engine(engine, question)
        assert detect_calls == []
        assert engine.code_graph.export_snapshot(include_communities=False)[2]["communities"] == []
        assert detect_calls == []

    def test_a_change_to_the_structure_invalidates_the_cache(
        self, engine: Any, tmp_path: Path, detect_calls: list[int]
    ) -> None:
        graph = engine.code_graph
        graph.export_snapshot()
        assert len(detect_calls) == 1
        (tmp_path / "project" / "extra.py").write_text(
            "import dependency\n\n\ndef extra():\n    return dependency.value()\n", encoding="utf-8"
        )
        engine.inventory.refresh()
        graph.update_files(["extra.py"])
        graph.export_snapshot()
        assert len(detect_calls) == 2
        graph.export_snapshot()
        assert len(detect_calls) == 2

    def test_removing_a_file_invalidates_the_cache(self, engine: Any, tmp_path: Path, detect_calls: list[int]) -> None:
        graph = engine.code_graph
        graph.export_snapshot()
        (tmp_path / "project" / "helper.py").unlink()
        graph.update_files(["helper.py"])
        graph.export_snapshot()
        assert len(detect_calls) == 2

    def test_a_rebuild_invalidates_the_cache(self, engine: Any, detect_calls: list[int]) -> None:
        graph = engine.code_graph
        graph.export_snapshot()
        graph.build_from_inventory()
        graph.export_snapshot()
        assert len(detect_calls) == 2

    def test_callers_cannot_corrupt_the_shared_cache(self, engine: Any, detect_calls: list[int]) -> None:
        graph = engine.code_graph
        communities = graph.export_snapshot()[2]["communities"]
        before = [list(group) for group in communities]
        for group in communities:
            group.append("intruso")
        communities.clear()
        assert graph.export_snapshot()[2]["communities"] == before
        assert len(detect_calls) == 1


class TestTruncationKeepsWhatMatters:
    def _hub_project(self, tmp_path: Path) -> Any:
        files = {
            "aaa_leaf.py": "def leaf():\n    return 0\n",
            "bbb_leaf.py": "def leaf():\n    return 0\n",
            "zzz_hub.py": "def hub():\n    return 1\n",
        }
        for index in range(6):
            files[f"user_{index}.py"] = "import zzz_hub\n\n\ndef use():\n    return zzz_hub.hub()\n"
        return _engine(tmp_path / "hub", files)

    def test_modules_come_first_and_the_most_connected_survive_the_cut(self, tmp_path: Path) -> None:
        graph = self._hub_project(tmp_path).code_graph
        nodes, _edges, stats, cut = graph.export_snapshot(max_nodes=3)
        assert cut is True and stats["truncated"] in (True, False)
        assert all(node.kind is NodeKind.MODULE for node in nodes)
        assert "zzz_hub.py" in {node.path for node in nodes}  # el alfabeto lo dejaria fuera
        assert "aaa_leaf.py" not in {node.path for node in nodes}

    def test_the_order_is_deterministic_and_untruncated_graphs_are_unchanged(self, tmp_path: Path) -> None:
        graph = self._hub_project(tmp_path).code_graph
        first = [node.id for node in graph.export_snapshot(max_nodes=3)[0]]
        assert first == [node.id for node in graph.export_snapshot(max_nodes=3)[0]]
        everything = graph.export_snapshot()[0]
        assert len(everything) == graph.node_count()
        modules = [node for node in everything if node.kind is NodeKind.MODULE]
        assert everything[: len(modules)] == tuple(modules)  # modulos primero siempre

    def test_the_cut_is_reported_honestly_in_the_desktop_snapshot(self, tmp_path: Path) -> None:
        engine = self._hub_project(tmp_path)
        snapshot = snapshot_for_engine(engine, max_nodes=3)
        assert snapshot["truncated"] is True and snapshot["exportTruncated"] is True
        assert len(snapshot["nodes"]) == 3  # type: ignore[arg-type]
