from __future__ import annotations

import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo.bridge.graph_service import snapshot_for_engine
from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig
from nexo.conversation_scope import ConversationScope
from nexo.core import ChatbotEngine
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager


def _engine(root: Path, conversation: str):
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    (root / f"{conversation}.py").write_text("import dependency\ndef entry(): return dependency.value()\n")
    (root / "dependency.py").write_text("def value(): return 1\n")
    context = ProjectContextManager(root, ".nexo_data")
    inventory = ProjectInventory(
        project_context=context, index_file=context.profile.data_dir / "index.json", max_file_chars=100_000
    )
    inventory.refresh()
    graph = CodeKnowledgeGraph(backend=DictGraphBackend(), config=GraphConfig(backend_pref="dict"), inventory=inventory)
    graph.build_from_inventory()
    return SimpleNamespace(
        conversation_scope=ConversationScope(conversation, root),
        code_graph=graph,
        inventory=inventory,
        project_context=context,
        pending_patch=None,
        pending_action=None,
        pending_plan=None,
        agent_runtime=None,
        event_bus=None,
        close=lambda: None,
    )


class _Client:
    def __init__(self, tmp_path, *, wired=True, engine_factory=None):
        self.events = []
        self.done = threading.Event()
        self.engines = {}

        def factory(conversation):
            builder = engine_factory or _engine
            return self.engines.setdefault(conversation, builder(tmp_path / conversation, conversation))

        def emit(event):
            self.events.append(event)
            if event["type"] == "error" or (event.get("id") == "request" and event["type"] != "graph.progress"):
                self.done.set()

        self.mux = BridgeMultiplexer(factory, emit, initial_conversation_id="a", request_handlers=None if wired else {})

    def call(self, kind, **args):
        self.done.clear()
        self.events.clear()
        self.mux.handle({"type": kind, "conversation_id": "a", "id": "request", **args})
        assert self.done.wait(10), self.events
        return [event for event in self.events if event.get("id") == "request" or event["type"] == "error"]


@pytest.mark.parametrize("wired", [False, True])
def test_graph_snapshot_requires_real_multiplexer_registration(tmp_path, wired):
    client = _Client(tmp_path, wired=wired)
    try:
        result = client.call("graph.get")[-1]
        assert result["type"] == ("graph.snapshot" if wired else "error")
        if wired:
            snapshot = result["snapshot"]
            assert snapshot["ready"]
            assert {node["path"] for node in snapshot["nodes"]} == {"a.py", "dependency.py"}
            assert any(edge["kind"] == "imports" for edge in snapshot["edges"])
            assert all("riskScore" in node for node in snapshot["nodes"])
            assert snapshot["communities"]
    finally:
        client.mux.close()


def test_graph_impact_subgraph_rebuild_and_answer_are_reachable(tmp_path):
    client = _Client(tmp_path)
    try:
        impact = client.call("graph.impact", paths=["dependency.py"])[-1]
        assert impact["type"] == "graph.impact.result"
        assert "a.py" in impact["impact"]["impact"]["direct_dependents"]
        subgraph = client.call("graph.subgraph", root="a.py", max_nodes=5)[-1]
        assert subgraph["type"] == "graph.subgraph.result" and subgraph["subgraph"]["nodes"]
        answer = client.call("graph.ask", question="dependency.py")[-1]
        assert answer["type"] == "graph.answer" and answer["answer"]["nodeIds"]
        assert answer["answer"]["usesModel"] is False
        (tmp_path / "a" / "new.py").write_text("import dependency\n")
        rebuilt = client.call("graph.rebuild")
        assert [item["phase"] for item in rebuilt if item["type"] == "graph.progress"] == ["started", "completed"]
        assert "new.py" in {node["path"] for node in rebuilt[-1]["snapshot"]["nodes"]}
    finally:
        client.mux.close()


def test_bounded_subgraph_reports_truncation_and_has_no_dangling_edges(tmp_path):
    client = _Client(tmp_path)
    try:
        exported = client.call("graph.subgraph", root="a.py", max_nodes=1)[-1]["subgraph"]
        assert exported["truncated"] is True
        assert len(exported["nodes"]) == 1
        ids = {node["id"] for node in exported["nodes"]}
        assert all(edge["src"] in ids and edge["dst"] in ids for edge in exported["edges"])
    finally:
        client.mux.close()


def test_graph_question_uses_the_selected_node_and_real_impact(tmp_path):
    client = _Client(tmp_path)
    try:
        answer = client.call("graph.ask", question="que se rompe si lo cambio?", selected_id="dependency.py")[-1][
            "answer"
        ]
        assert answer["kind"] == "impact"
        assert answer["values"]["dependents"] == 1
        assert answer["values"]["path"] == "dependency.py"
        assert answer["usesModel"] is False
    finally:
        client.mux.close()


@pytest.mark.parametrize("nested", [False, True])
def test_graph_queries_reach_real_conversation_engine_with_explicit_root(tmp_path, monkeypatch, nested):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    project = repo / "sub" if nested else repo
    project.mkdir(exist_ok=True)
    (project / "a.py").write_text("import dependency\ndef entry(): return dependency.value()\n")
    (project / "dependency.py").write_text("def value(): return 1\n")
    (repo / "outside.py").write_text("OUTSIDE_SCOPE = True\n")
    monkeypatch.setenv("NEXO_GRAPH_ENABLED", "1")
    monkeypatch.setenv("NEXO_GRAPH_BACKEND", "dict")

    def no_network(*args, **kwargs):
        raise AssertionError("Structural graph queries must not call a provider")

    monkeypatch.setattr("requests.sessions.Session.request", no_network)

    def factory(_root, conversation):
        return ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=tmp_path / "data",
            primary_working_directory=project,
            open_as_project=True,
            resume_jobs=False,
        )

    client = _Client(tmp_path, engine_factory=factory)
    try:
        rebuilt = client.call("graph.rebuild")[-1]
        assert rebuilt["type"] == "graph.snapshot", rebuilt
        snapshot = rebuilt["snapshot"]
        assert snapshot["ready"]
        assert "a.py" in {node["path"] for node in snapshot["nodes"]}
        if nested:
            assert "outside.py" not in {node["path"] for node in snapshot["nodes"]}
        engine = client.engines["a"]
        assert engine.code_graph is engine.analysis.code_graph
        assert engine.code_graph.workspace_root == project.resolve()
        assert engine.project_context.profile.root_path == project.resolve()
        answer = client.call("graph.ask", question="impacto", selected_id="dependency.py")[-1]
        assert answer["type"] == "graph.answer", answer
        assert answer["answer"]["kind"] == "impact"
        assert answer["answer"]["values"]["dependents"] == 1
        assert answer["answer"]["usesModel"] is False
        path = client.call("graph.ask", question="path from a.py to dependency.py")[-1]
        assert path["answer"]["nodeIds"] == ["a.py", "dependency.py"]
    finally:
        client.mux.close()


def test_graph_question_resolves_dependency_paths_and_reports_missing_selection(tmp_path):
    client = _Client(tmp_path)
    try:
        answer = client.call("graph.ask", question="camino de a.py a dependency.py")[-1]["answer"]
        assert answer["kind"] == "path_found"
        assert answer["nodeIds"] == ["a.py", "dependency.py"]
        reverse = client.call("graph.ask", question="path from dependency.py to a.py")[-1]["answer"]
        assert reverse["kind"] == "path_missing"
        missing = client.call("graph.ask", question="impacto", selected_id="old-project.py")[-1]["answer"]
        assert missing["kind"] == "node_missing"
        assert not missing["nodeIds"]
    finally:
        client.mux.close()


@pytest.mark.parametrize(
    "kind,args",
    [
        ("graph.get", {"max_nodes": True}),
        ("graph.impact", {"paths": []}),
        ("graph.subgraph", {"root": ""}),
        ("graph.ask", {"question": ""}),
    ],
)
def test_graph_invalid_request_has_correlated_error(tmp_path, kind, args):
    client = _Client(tmp_path)
    try:
        result = client.call(kind, **args)[-1]
        assert (result["type"], result["id"], result["conversation_id"]) == ("error", "request", "a")
    finally:
        client.mux.close()


def test_graph_snapshot_is_bounded_without_dangling_edges(tmp_path):
    engine = _engine(tmp_path, "a")
    nodes, edges, stats, cut = engine.code_graph.export_snapshot(max_nodes=1)
    assert len(nodes) == 1 and cut
    assert all(edge.src in {node.id for node in nodes} and edge.dst in {node.id for node in nodes} for edge in edges)
    assert stats["node_count"] > 1


def test_graph_reports_real_file_lines_and_static_repository_ceiling(tmp_path):
    engine = _engine(tmp_path, "a")
    checker = tmp_path / "scripts" / "check_architecture.py"
    checker.parent.mkdir()
    checker.write_text("raise RuntimeError('must never execute')\nLOC_CEILINGS: dict[str, int] = {'a.py': 17}\n")
    engine.inventory.refresh()
    engine.code_graph.build_from_inventory()
    snapshot = snapshot_for_engine(engine)
    module = next(node for node in snapshot["nodes"] if node["id"] == "a.py")
    assert module["loc"] == 2
    assert module["locCeiling"] == 17
    assert module["locCeilingSource"] == "scripts/check_architecture.py:LOC_CEILINGS"


def test_graph_file_metrics_survive_restart_and_follow_edits(tmp_path):
    engine = _engine(tmp_path, "a")
    checker = tmp_path / "scripts" / "check_architecture.py"
    checker.parent.mkdir()
    checker.write_text("LOC_CEILINGS = {'a.py': 11}\n")
    engine.inventory.refresh()
    storage = engine.project_context.profile.data_dir / "graph"
    graph = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        config=GraphConfig(backend_pref="dict"),
        inventory=engine.inventory,
        storage_dir=storage,
    )
    graph.build_from_inventory()
    assert graph.save().exists()
    restored = CodeKnowledgeGraph(
        backend=DictGraphBackend(),
        config=GraphConfig(backend_pref="dict"),
        inventory=engine.inventory,
        storage_dir=storage,
    )
    assert restored.load()
    engine.code_graph = restored
    module = next(node for node in snapshot_for_engine(engine)["nodes"] if node["id"] == "a.py")
    assert (module["loc"], module["locCeiling"]) == (2, 11)
    (tmp_path / "a.py").write_text("# changed\nimport dependency\ndef entry():\n    return dependency.value()\n")
    restored.update_files(["a.py"])
    module = next(node for node in snapshot_for_engine(engine)["nodes"] if node["id"] == "a.py")
    assert module["loc"] == 4
    checker.unlink()
    engine.inventory.refresh()
    restored.update_files(["scripts/check_architecture.py"])
    module = next(node for node in snapshot_for_engine(engine)["nodes"] if node["id"] == "a.py")
    assert "locCeiling" not in module


def test_poisoned_inventory_cannot_make_graph_read_a_parent_file(tmp_path):
    root = tmp_path / "workspace"
    engine = _engine(root, "a")
    (tmp_path / "outside.py").write_text("def foreign_symbol(): return 'outside'\n")
    index = engine.inventory.refresh()
    index.files[0] = replace(index.files[0], path="../outside.py")
    engine.code_graph.build_from_inventory()
    nodes, _, _, _ = engine.code_graph.export_snapshot()
    assert not any("outside" in node.id or "foreign_symbol" in node.name for node in nodes)


@pytest.mark.parametrize("kind,args", [("graph.get", {}), ("graph.impact", {"paths": ["b.py"]}), ("graph.rebuild", {})])
def test_graph_never_uses_inventory_bound_to_another_project(tmp_path, kind, args):
    client = _Client(tmp_path)
    try:
        client.call("graph.get")
        foreign = _engine(tmp_path / "foreign", "b")
        client.engines["a"].code_graph = foreign.code_graph
        result = client.call(kind, **args)[-1]
        assert result["type"] == "error"
        assert "b.py" not in str(result)
    finally:
        client.mux.close()
