"""Benchmark cualitativo de retrieval arquitectonico: GRAFO vs baseline lexico.

Responde a la pregunta de la auditoria (Vista B): preguntas como "que modulos
dependen de risk_policy.py" mejoran con el grafo de codigo frente a retrieval
lexico/BFS tradicional?

Metodo (local, sin red ni modelo):
  - GROUND TRUTH: importadores REALES del modulo objetivo, con parseo AST exacto
    (import / from-import, incluidos relativos). Determinista.
  - GRAFO: CodeKnowledgeGraph.get_import_dependents (aristas IMPORTS, alineadas
    con el ground truth) / impact_surface (Vista C) para "que tests correr".
    get_dependents (IMPORTS+CALLS) se reporta como recuento suplementario.
  - BASELINE lexico: archivos cuyo texto contiene el token del modulo (lo que haria
    un grep/retrieval por palabra), inevitablemente ruidoso (comentarios, substrings).
  - El inventario se refresca forzado (full re-index): reproducible en cualquier
    checkout, sin depender del estado de .chatbot_data.
  - Se mide precision, recall y latencia de cada metodo contra el ground truth, y se
    emite una recomendacion HONESTA sobre GraphRAG ON/OFF.

Uso:
    python benchmarks/bench_retrieval.py [--json out.json] [--md out.md]
"""

from __future__ import annotations
# ruff: noqa: E402, I001

import argparse
import ast
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexo.code_graph import build_code_graph
from nexo.config import load_graph_config
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager


# Consultas arquitectonicas. token = palabra que un baseline lexico usaria.
DEPENDENCY_QUERIES = (
    {"q": "que modulos dependen de risk_policy.py", "target": "nexo/risk_policy.py", "token": "risk_policy"},
    {"q": "que modulos dependen de workspace_locks.py", "target": "nexo/workspace_locks.py", "token": "workspace_locks"},
    {"q": "que componentes intervienen en approvals", "target": "nexo/runtime/approvals.py", "token": "approvals"},
    {"q": "que depende de model_caller.py (egress cloud)", "target": "nexo/model_caller.py", "token": "model_caller"},
    {"q": "que depende de patcher.py (patch->test->repair)", "target": "nexo/patcher.py", "token": "patcher"},
)


def _build(workspace: Path):
    context = ProjectContextManager(workspace, ".chatbot_data")
    inventory = ProjectInventory(
        project_context=context,
        index_file=context.profile.index_file,
        max_file_chars=18000,
    )
    inventory.refresh(force=True)
    # force=True: el bench debe medir el grafo sobre un inventario fresco y
    # reproducible. El refresh incremental reutiliza entradas del indice en
    # .chatbot_data cuando el mtime no cambia; sobre un checkout con indice
    # stale el grafo se construia incompleto y las metricas caian sin que el
    # codigo del grafo hubiera cambiado (hallazgo #0053).
    graph = build_code_graph(load_graph_config(), inventory)
    if graph is None:
        raise SystemExit("Graph layer deshabilitado (NEXO_GRAPH_ENABLED=0); no se puede benchmarkear.")
    # El benchmark mide calidad del grafo, no el arranque: sin el timeout de produccion
    # (un runner lento lo agotaba y el grafo quedaba vacio en fallback).
    graph.build_timeout_seconds = 0.0
    graph.build_from_inventory(inventory)
    if not graph.is_ready():
        raise SystemExit("Graph layer: el build no quedo listo; no se puede benchmarkear.")
    return graph


def _nexo_py_files() -> list[Path]:
    return sorted((ROOT / "nexo").rglob("*.py"))


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _ground_truth_importers(target: str, files: list[Path]) -> set[str]:
    """Importadores REALES del modulo (AST exacto). Determinista.

    Se parsea con ``ast`` (no regex): un patron regex con ``\\s`` cruza lineas y
    conto como importador un archivo que solo asignaba una variable homonima,
    inflando el ground truth y castigando el recall del grafo injustamente.
    """
    dotted = target[:-3].replace("/", ".")  # nexo/risk_policy.py -> nexo.risk_policy
    parent, _, stem = dotted.rpartition(".")
    importers: set[str] = set()
    for path in files:
        rel = _rel(path)
        if rel == target:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        if _imports_target(tree, dotted=dotted, parent=parent, stem=stem, rel=rel):
            importers.add(rel)
    return importers


def _imports_target(tree: ast.AST, *, dotted: str, parent: str, stem: str, rel: str) -> bool:
    # Paquete del archivo (nexo/bridge/foo.py -> nexo.bridge) para resolver
    # imports relativos (`from .. import risk_policy`) al modulo absoluto.
    parts = Path(rel).parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name == dotted for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level > 0:
                base = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                module = ".".join((*base, module)) if module else ".".join(base)
            if module == dotted:
                return True
            if parent and module == parent and any(alias.name == stem for alias in node.names):
                return True
    return False


def _lexical_matches(token: str, files: list[Path], target: str) -> set[str]:
    rx = re.compile(rf"\b{re.escape(token)}\b")
    out: set[str] = set()
    for path in files:
        rel = _rel(path)
        if rel == target:
            continue
        if rx.search(path.read_text(encoding="utf-8", errors="replace")):
            out.add(rel)
    return out


def _precision_recall(answer: set[str], truth: set[str]) -> tuple[float, float, int]:
    if not truth:
        return (1.0 if not answer else 0.0), 1.0, 0
    tp = len(answer & truth)
    precision = tp / len(answer) if answer else 0.0
    recall = tp / len(truth)
    return round(precision, 3), round(recall, 3), tp


def _timed(fn) -> tuple[object, float]:
    start = time.perf_counter()
    value = fn()
    return value, round((time.perf_counter() - start) * 1000, 3)


def run_benchmark(workspace: Path | None = None) -> dict[str, object]:
    graph = _build(workspace or ROOT)
    files = _nexo_py_files()
    results = []
    for case in DEPENDENCY_QUERIES:
        target = case["target"]
        truth = {p for p in _ground_truth_importers(target, files) if p.startswith("nexo/")}

        graph_answer_raw, graph_ms = _timed(lambda t=target: graph.get_import_dependents([t], depth=1))
        graph_answer = {str(p).replace("\\", "/") for p in graph_answer_raw if str(p).startswith("nexo/")}
        lex_answer_raw, lex_ms = _timed(lambda c=case: _lexical_matches(c["token"], files, c["target"]))
        lex_answer = {p for p in lex_answer_raw if p.startswith("nexo/")}
        # Suplementario (sin score): dependientes reales que usa la vista C de
        # impacto, incluyendo aristas CALLS heuristicas. No se compara contra el
        # ground truth de importadores puro: es una metrica distinta por diseno.
        dependents_all = {
            str(p).replace("\\", "/") for p in graph.get_dependents([target], depth=1) if str(p).startswith("nexo/")
        }

        g_p, g_r, g_tp = _precision_recall(graph_answer, truth)
        l_p, l_r, l_tp = _precision_recall(lex_answer, truth)
        results.append(
            {
                "query": case["q"],
                "target": target,
                "ground_truth_size": len(truth),
                "graph": {"precision": g_p, "recall": g_r, "hits": g_tp, "returned": len(graph_answer), "latency_ms": graph_ms},
                "lexical": {"precision": l_p, "recall": l_r, "hits": l_tp, "returned": len(lex_answer), "latency_ms": lex_ms},
                "dependents_imports_plus_calls": len(dependents_all),
            }
        )

    # "Si cambio jobs.py, que tests debo ejecutar" -> Vista C (impact_surface).
    impact, impact_ms = _timed(lambda: graph.impact_surface(["nexo/jobs.py"]))
    impact_view = {
        "query": "si cambio jobs.py, que tests debo ejecutar",
        "direct_dependents": len(impact.direct_dependents),
        "affected_tests": len(impact.affected_tests),
        "sample_tests": list(impact.affected_tests)[:5],
        "risk_level": impact.risk_level.value,
        "latency_ms": impact_ms,
    }

    def _avg(method: str, metric: str) -> float:
        vals = [float(r[method][metric]) for r in results]
        return round(sum(vals) / len(vals), 3) if vals else 0.0

    graph_p, graph_r = _avg("graph", "precision"), _avg("graph", "recall")
    lex_p, lex_r = _avg("lexical", "precision"), _avg("lexical", "recall")
    recommendation = _recommendation(graph_p, graph_r, lex_p, lex_r)
    return {
        "schema": "nexo.bench_retrieval/1.1",
        "backend": type(graph.backend).__name__,
        "methodology_note": (
            "Ground truth = importadores reales (parseo AST exacto). Inventario forzado fresco "
            "(refresh(force=True)): el incremental sobre .chatbot_data stale produjo las cifras "
            "0.20/0.067 documentadas antes de la correccion (issue #0053). La metrica con score usa "
            "get_import_dependents (aristas IMPORTS, alineada con el ground truth de importadores); "
            "get_dependents (IMPORTS+CALLS heuristicas, la primitiva de la vista C de impacto) se "
            "reporta como recuento suplementario sin score. El contraste relevante es contra el "
            "baseline lexico, cuyos falsos positivos (substrings/comentarios) castigan su precision."
        ),
        "summary": {
            "graph_precision_avg": graph_p,
            "graph_recall_avg": graph_r,
            "lexical_precision_avg": lex_p,
            "lexical_recall_avg": lex_r,
            "graph_latency_ms_avg": _avg("graph", "latency_ms"),
            "lexical_latency_ms_avg": _avg("lexical", "latency_ms"),
        },
        "dependency_queries": results,
        "impact_query": impact_view,
        "recommendation": recommendation,
    }


def _recommendation(graph_p: float, graph_r: float, lex_p: float, lex_r: float) -> str:
    # Decision honesta basada en evidencia: el grafo gana en consultas de dependencia
    # si su precision supera claramente al baseline lexico con recall comparable.
    if graph_p >= lex_p + 0.15 and graph_r >= lex_r - 0.05:
        return (
            f"El grafo gana en consultas arquitectonicas (precision {graph_p} vs {lex_p} lexico, "
            f"recall {graph_r} vs {lex_r}). Mantener la Vista A (substrate ON) y considerar "
            "GraphRAG ON para intent=architecture/function donde la precision de dependientes importa. "
            "Para retrieval general el baseline sigue siendo aceptable; GraphRAG puede quedar OFF por defecto."
        )
    if graph_p < lex_p:
        return (
            f"El baseline lexico iguala o supera al grafo (precision lexico {lex_p} vs {graph_p}). "
            "GraphRAG no justifica activarse por defecto; mantener OFF."
        )
    return (
        f"Resultado mixto (grafo precision {graph_p}/recall {graph_r} vs lexico {lex_p}/{lex_r}). "
        "GraphRAG puede seguir OFF por defecto; el substrate (Vista A/C) ya aporta valor en impacto pre-patch."
    )


def _to_markdown(report: dict) -> str:
    s = report["summary"]
    lines = [
        "# Benchmark de retrieval arquitectonico: grafo vs lexico",
        "",
        f"Backend de grafo: `{report['backend']}`",
        "",
        "| Metodo | Precision (avg) | Recall (avg) | Latencia ms (avg) |",
        "|---|---|---|---|",
        f"| Grafo (get_import_dependents) | {s['graph_precision_avg']} | {s['graph_recall_avg']} | {s['graph_latency_ms_avg']} |",
        f"| Lexico (baseline) | {s['lexical_precision_avg']} | {s['lexical_recall_avg']} | {s['lexical_latency_ms_avg']} |",
        "",
        "## Por consulta",
        "",
        "| Consulta | GT | Grafo P/R | Lexico P/R | Deps reales (imports+calls) |",
        "|---|---|---|---|---|",
    ]
    for r in report["dependency_queries"]:
        g, lx = r["graph"], r["lexical"]
        lines.append(
            f"| {r['query']} | {r['ground_truth_size']} | {g['precision']}/{g['recall']} | {lx['precision']}/{lx['recall']} | {r['dependents_imports_plus_calls']} |"
        )
    iq = report["impact_query"]
    lines += [
        "",
        "## Vista C (impacto pre-patch)",
        "",
        f"- `{iq['query']}`: {iq['direct_dependents']} dependiente(s) directo(s), "
        f"{iq['affected_tests']} test(s) afectado(s), riesgo {iq['risk_level']} "
        f"({iq['latency_ms']} ms).",
        "",
        "## Recomendacion",
        "",
        report["recommendation"],
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark retrieval grafo vs lexico (arquitectonico).")
    parser.add_argument("--json", type=Path, help="ruta de salida JSON")
    parser.add_argument("--md", type=Path, help="ruta de salida Markdown")
    args = parser.parse_args(argv)

    report = run_benchmark()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(_to_markdown(report), encoding="utf-8")
    print(_to_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
