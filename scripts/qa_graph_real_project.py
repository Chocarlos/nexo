"""QA del grafo sobre un proyecto REAL (NEXO-4pb.10): handlers graph.* del bridge con el motor real.

Los tests del grafo usan proyectos de 2-5 archivos; los defectos de escala (tiempos, topes, saneado en Desktop) solo
aparecen con un repositorio de verdad. Este script crea el ``ChatbotEngine`` real sobre ``--root`` (por defecto, este
repositorio), pide por el multiplexor del bridge ``graph.get``, ``graph.rebuild``, ``graph.impact``,
``graph.subgraph`` y ``graph.ask`` y mide tiempo, tamano y topes de cada respuesta. No usa modelos ni red.

    PYTHONPATH=. python scripts/qa_graph_real_project.py --out informe.json --snapshot-out snapshot.json

``--snapshot-out`` guarda el evento ``graph.snapshot`` completo para pasarlo por el validador de Desktop
(``desktop/src/main/ndjson.ts``). Tarda: crear el motor sobre este repositorio son ~60 s y el rebuild ~10-15 s.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

QUESTIONS = (
    "quien depende de {probe}",
    "que importa {probe}",
    "tests de {probe}",
    "modulo mas conectado",
    "camino de {probe} a nexo/shell_runner.py",
    "como funciona la memoria",
)
REQUEST_TIMEOUT_SECONDS = 600.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="proyecto a analizar")
    parser.add_argument(
        "--probe", default="nexo/bridge/multiplexer.py", help="archivo para impacto, subgrafo y preguntas"
    )
    parser.add_argument("--out", type=Path, help="guarda el informe JSON aqui")
    parser.add_argument("--snapshot-out", type=Path, help="guarda el evento graph.snapshot completo aqui")
    args = parser.parse_args()
    os.environ.setdefault("NEXO_GRAPH_ENABLED", "1")

    from nexo.bridge.multiplexer import BridgeMultiplexer
    from nexo.core import ChatbotEngine

    root = args.root.resolve()
    data = Path(tempfile.mkdtemp(prefix="nexo-qa-graph-"))
    events: list[dict[str, Any]] = []
    done = threading.Event()
    report: dict[str, Any] = {"root": str(root)}

    def factory(conversation: str) -> Any:
        started = time.perf_counter()
        engine = ChatbotEngine.create_for_conversation(
            conversation_id=conversation,
            data_root=data / "data",
            primary_working_directory=root,
            open_as_project=True,
            resume_jobs=False,
        )
        report["engine_seconds"] = round(time.perf_counter() - started, 2)
        return engine

    def emit(event: dict[str, Any]) -> None:
        events.append(event)
        if event["type"] == "error" or (event.get("id") == "req" and event["type"] != "graph.progress"):
            done.set()

    mux = BridgeMultiplexer(factory, emit, initial_conversation_id="a")

    def call(kind: str, **fields: Any) -> tuple[dict[str, Any], float, list[dict[str, Any]]]:
        done.clear()
        events.clear()
        started = time.perf_counter()
        mux.handle({"type": kind, "conversation_id": "a", "id": "req", **fields})
        if not done.wait(REQUEST_TIMEOUT_SECONDS):
            raise TimeoutError(f"{kind} no respondio en {REQUEST_TIMEOUT_SECONDS:.0f} s")
        elapsed = time.perf_counter() - started
        mine = [event for event in events if event.get("id") == "req" or event["type"] == "error"]
        return mine[-1], elapsed, mine

    def size(event: dict[str, Any]) -> int:
        return len(json.dumps(event, ensure_ascii=False).encode("utf-8"))

    try:
        last, seconds, _ = call("graph.get")
        initial = last.get("snapshot", {})
        report["get_initial"] = {
            "seconds": round(seconds, 2),
            "ready": initial.get("ready"),
            "building": initial.get("building"),
            "nodes": len(initial.get("nodes", [])),
        }
        last, seconds, mine = call("graph.rebuild")
        snapshot = last.get("snapshot", {})
        report["rebuild"] = {
            "seconds": round(seconds, 2),
            "phases": [event.get("phase") for event in mine if event["type"] == "graph.progress"],
            "bytes": size(last),
            "nodes": len(snapshot.get("nodes", [])),
            "edges": len(snapshot.get("edges", [])),
            "communities": len(snapshot.get("communities", [])),
            "node_count": snapshot.get("node_count"),
            "edge_count": snapshot.get("edge_count"),
            "files_tracked": snapshot.get("files_tracked"),
            "truncated": snapshot.get("truncated"),
            "edges_by_kind": snapshot.get("edges_by_kind"),
        }
        if args.snapshot_out and last.get("type") == "graph.snapshot":
            args.snapshot_out.write_text(json.dumps(last, ensure_ascii=False), encoding="utf-8")
        last, seconds, _ = call("graph.get")
        report["get"] = {"seconds": round(seconds, 2), "bytes": size(last)}
        probe = args.probe
        last, seconds, _ = call("graph.impact", paths=[probe])
        impact = last.get("impact", {}).get("impact", {})
        report["impact"] = {
            "seconds": round(seconds, 3),
            "type": last["type"],
            "direct_dependents": len(impact.get("direct_dependents", [])),
        }
        last, seconds, _ = call("graph.subgraph", root=probe, max_nodes=50)
        subgraph = last.get("subgraph", {})
        report["subgraph"] = {
            "seconds": round(seconds, 3),
            "nodes": len(subgraph.get("nodes", [])),
            "edges": len(subgraph.get("edges", [])),
            "truncated": subgraph.get("truncated"),
        }
        report["ask"] = []
        for template in QUESTIONS:
            question = template.format(probe=probe)
            last, seconds, _ = call("graph.ask", question=question)
            answer = last.get("answer", {})
            report["ask"].append(
                {
                    "question": question,
                    "seconds": round(seconds, 3),
                    "kind": answer.get("kind"),
                    "usesModel": answer.get("usesModel"),
                    "text": str(answer.get("text", ""))[:200],
                }
            )
    finally:
        mux.close()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
