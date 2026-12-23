from dataclasses import replace
from unittest.mock import patch

from nexo.bridge.graph_answers import answer_for_engine
from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import CommunitySummary
from nexo.graphrag import CommunitySummaryStore
from tests.test_bridge_graph import _engine


def test_explicit_question_target_wins_over_selected_node(tmp_path):
    engine = _engine(tmp_path, "a")
    answer = answer_for_engine(engine, "impacto de dependency.py", selected_id="a.py")
    assert answer["values"]["path"] == "dependency.py"
    assert answer["values"]["dependents"] == 1


def test_dependency_paths_preserve_direction_and_visit_bound(tmp_path):
    graph = _engine(tmp_path, "a").code_graph
    assert graph.dependency_path("a.py", "dependency.py") == (["a.py", "dependency.py"], False)
    assert graph.dependency_path("dependency.py", "a.py") == (None, False)
    assert graph.dependency_path("a.py", "dependency.py", max_visited=1) == (None, True)
    assert graph.dependency_path("a.py", "a.py") == (["a.py"], False)
    assert graph.dependency_path("missing", "a.py")[0] is None


def test_disabled_or_missing_graph_never_certifies_no_impact(tmp_path):
    engine = _engine(tmp_path, "a")
    engine.code_graph.config = replace(engine.code_graph.config, enabled=False)
    assert answer_for_engine(engine, "a.py")["kind"] == "unavailable"
    engine.code_graph = None
    assert answer_for_engine(engine, "a.py")["kind"] == "unavailable"


def test_disabled_graphrag_does_not_read_summary_store(tmp_path):
    engine = _engine(tmp_path, "a")
    engine.code_graph.config = replace(engine.code_graph.config, graphrag_enabled=False)
    with patch("nexo.bridge.graph_answers.CommunitySummaryStore.for_graph") as store:
        assert answer_for_engine(engine, "architecture")["kind"] == "node_missing"
    store.assert_not_called()


def test_saved_graphrag_context_is_reachable_without_calling_a_model(tmp_path):
    engine = _engine(tmp_path, "a")
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        inventory=engine.inventory,
        config=replace(engine.code_graph.config, graphrag_enabled=True),
        storage_dir=tmp_path / ".cache",
    )
    graph.build_from_inventory()
    engine.code_graph = graph
    CommunitySummaryStore.for_graph(graph).save_all(
        [
            CommunitySummary(
                community_id="live",
                member_node_ids=["a.py"],
                member_paths=["a.py"],
                title="Architecture",
                summary="Architecture context from the saved project summary.",
                keywords=["architecture"],
                generated_by="fixture",
                generated_at="2026-10-18",
            ),
            CommunitySummary(
                community_id="foreign",
                member_node_ids=["outside.py"],
                member_paths=["outside.py"],
                title="Architecture foreign",
                summary="FOREIGN-CONTENT",
                keywords=["architecture"],
                generated_by="fixture",
                generated_at="2026-10-18",
            ),
        ]
    )
    answer = answer_for_engine(engine, "architecture")
    assert answer["kind"] == "retrieval"
    assert answer["usesModel"] is False
    assert answer["nodeIds"] == ["a.py"]
    assert "FOREIGN-CONTENT" not in str(answer)


def test_partial_graph_marks_impact_partial(tmp_path):
    engine = _engine(tmp_path, "a")
    engine.code_graph.config = replace(engine.code_graph.config, max_nodes=1)
    engine.code_graph.build_from_inventory()
    answer = answer_for_engine(engine, "a.py")
    assert answer["kind"] == "impact"
    assert answer["truncated"] is True


def test_deleted_selection_is_not_reported_as_zero_impact(tmp_path, monkeypatch):
    engine = _engine(tmp_path, "a")
    graph = engine.code_graph
    original = graph.get_node
    export = graph.export_snapshot
    removed = False
    snapshot_done = False

    def snapshot(**kwargs):
        nonlocal snapshot_done
        result = export(**kwargs)
        snapshot_done = True
        return result

    def lookup(node_id):
        nonlocal removed
        node = original(node_id)
        if node_id == "dependency.py" and snapshot_done and not removed:
            removed = True
            (tmp_path / "dependency.py").unlink()
            graph.update_files(["dependency.py"])
        return node

    monkeypatch.setattr(graph, "get_node", lookup)
    monkeypatch.setattr(graph, "export_snapshot", snapshot)
    result = answer_for_engine(engine, "que se rompe?", selected_id="dependency.py")
    assert result["kind"] == "node_missing"
