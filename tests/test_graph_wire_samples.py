"""Muestras de cable del grafo (NEXO-4pb.10): lo que los handlers REALES emiten por el bridge.

``docs/contracts/graph-wire-samples.json`` lo consume ``desktop/src/main/ndjson.graph.test.ts``, que lo pasa por el
validador del proceso principal Y por los parsers del renderer. Sin esta cadena, Python y TypeScript se probaban por
separado y el QA sobre el proyecto real encontro que Desktop nunca recibia los nodos: el proceso principal borraba
``path`` y los arrays de mas de 256 elementos. Regenerar tras un cambio de contrato:
    NEXO_UPDATE_GRAPH_SAMPLES=1 python -m pytest tests/test_graph_wire_samples.py
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexo.bridge.multiplexer import BridgeMultiplexer
from nexo.code_graph import CodeKnowledgeGraph, DictGraphBackend
from nexo.code_graph_contracts import GraphConfig
from nexo.conversation_scope import ConversationScope
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager

SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "graph-wire-samples.json"
PROJECT = {
    "a.py": "import dependency\nimport helper\n\n\ndef entry():\n    return dependency.value()\n",
    "b.py": "import a\nimport dependency\n\n\ndef main():\n    return a.entry()\n",
    "dependency.py": "def value():\n    return 1\n",
    "helper.py": "def util():\n    return 2\n",
    "tests/test_a.py": "import a\n\n\ndef test_entry():\n    assert a.entry() == 1\n",
}
FIXED_TIME = "2026-01-01T00:00:00Z"
QUESTIONS = (
    ("impact", "quien depende de dependency.py"),
    ("dependencies", "que importa a.py"),
    ("tests", "tests de a.py"),
    ("hubs", "modulos mas conectados"),
    ("path_found", "camino de b.py a dependency.py"),
    ("node_missing", "como funciona la memoria"),
)


def _engine(root: Path, conversation: str) -> Any:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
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


def _stable(value: Any) -> Any:
    """Quita lo que cambia entre ejecuciones (marcas de tiempo) para que el fichero sea reproducible."""
    if isinstance(value, dict):
        return {
            key: (FIXED_TIME if key in {"built_at", "builtAt"} and item else _stable(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_stable(item) for item in value]
    return value


def _collect(tmp_path: Path) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    done = threading.Event()
    engines: dict[str, Any] = {}

    def factory(conversation: str) -> Any:
        return engines.setdefault(conversation, _engine(tmp_path / conversation, conversation))

    def emit(event: dict[str, Any]) -> None:
        events.append(event)
        if event["type"] == "error" or (event.get("id") == "req" and event["type"] != "graph.progress"):
            done.set()

    mux = BridgeMultiplexer(factory, emit, initial_conversation_id="a")
    collected: dict[str, Any] = {}

    def call(kind: str, **args: Any) -> dict[str, Any]:
        done.clear()
        events.clear()
        mux.handle({"type": kind, "conversation_id": "a", "id": "req", **args})
        assert done.wait(20), events
        return [event for event in events if event.get("id") == "req" or event["type"] == "error"][-1]

    try:
        collected["graph.snapshot"] = call("graph.get")
        collected["graph.impact.result"] = call("graph.impact", paths=["dependency.py"])
        collected["graph.subgraph.result"] = call("graph.subgraph", root="a.py", max_nodes=10)
        collected["graph.answers"] = {kind: call("graph.ask", question=question) for kind, question in QUESTIONS}
    finally:
        mux.close()
    return _stable(collected)


def test_the_wire_samples_match_what_the_real_handlers_emit(tmp_path: Path) -> None:
    current = _collect(tmp_path)
    if os.environ.get("NEXO_UPDATE_GRAPH_SAMPLES") == "1":
        SAMPLES.write_text(json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(SAMPLES.read_text(encoding="utf-8"))
    assert current == recorded, (
        "el contrato del grafo cambio: regenera docs/contracts/graph-wire-samples.json (ver la docstring)"
    )


def test_the_samples_cover_the_shapes_the_desktop_parsers_require() -> None:
    samples = json.loads(SAMPLES.read_text(encoding="utf-8"))
    snapshot = samples["graph.snapshot"]["snapshot"]
    assert snapshot["nodes"] and snapshot["edges"]
    assert all("path" in node and "kind" in node and "id" in node for node in snapshot["nodes"])
    assert samples["graph.impact.result"]["impact"]["impact"]["changed_paths"] == ["dependency.py"]
    answers = samples["graph.answers"]
    assert {kind: answer["answer"]["kind"] for kind, answer in answers.items()} == {kind: kind for kind, _ in QUESTIONS}
    assert answers["impact"]["answer"]["values"]["path"] == "dependency.py"


@pytest.mark.parametrize("kind", [kind for kind, _ in QUESTIONS])
def test_every_answer_value_is_wire_friendly(kind: str) -> None:
    """Los valores que el renderer lee son cadenas o enteros; nunca claves con rutas como nombre."""
    answer = json.loads(SAMPLES.read_text(encoding="utf-8"))["graph.answers"][kind]["answer"]
    for key, value in answer["values"].items():
        assert key.isidentifier(), f"{kind}: la clave {key!r} no es un identificador"
        assert isinstance(value, (str, int)) and not isinstance(value, bool)
