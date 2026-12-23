"""Offline file-retrieval benchmark with a frozen tuning set and independent holdout."""

from __future__ import annotations

# ruff: noqa: E402
import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from statistics import mean
from time import perf_counter, process_time
from typing import TypeVar

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexo.code_graph import build_code_graph
from nexo.code_graph_contracts import GraphConfig
from nexo.graphrag import summarize_graph_communities
from nexo.inventory import ProjectInventory
from nexo.project_context import ProjectContextManager
from nexo.retrieval import RetrievalEngine

CORPUS = Path(__file__).with_name("fixtures") / "rag_corpus.json"
RRF_K = 60
_STOP_WORDS = frozenset(
    "a an and are can code do does find for from how in into is it locate module of on or the to used we where which with "
    "que de el en la las los para por un una donde identifica buscar".split()
)
Ranker = Callable[[str], list[str]]
_T = TypeVar("_T")


@dataclass(frozen=True)
class Query:
    id: str
    query: str
    relevant: frozenset[str]


@dataclass(frozen=True)
class Dataset:
    id: str
    split: str
    root_kind: str
    paths: tuple[str, ...]
    files: dict[str, str]
    queries: tuple[Query, ...]


@dataclass(frozen=True)
class Ranking:
    query: Query
    files: tuple[str, ...]
    latency_ms: float


def _safe_relative_path(raw: str) -> str:
    candidate = PurePosixPath(raw)
    if candidate.is_absolute() or any(
        part in {"", ".", ".."} or ":" in part or "\\" in part for part in candidate.parts
    ):
        raise ValueError(f"Invalid corpus path: {raw!r}")
    normalized = candidate.as_posix()
    if normalized != raw or normalized == ".":
        raise ValueError(f"Noncanonical corpus path: {raw!r}")
    return normalized


def load_corpus(path: Path = CORPUS) -> tuple[tuple[Dataset, ...], str]:
    blob = path.read_bytes()
    payload = json.loads(blob)
    if payload["schema_version"] != 1 or payload["unit"] != "project relative file":
        raise ValueError("Unsupported corpus schema or relevance unit.")
    datasets: list[Dataset] = []
    for item in payload["sets"]:
        files = {_safe_relative_path(name): source for name, source in item.get("files", {}).items()}
        paths = tuple(_safe_relative_path(name) for name in item.get("paths", ()))
        queries = tuple(
            Query(case["id"], case["query"], frozenset(_safe_relative_path(name) for name in case["relevant"]))
            for case in item["cases"]
        )
        if not queries or len({query.id for query in queries}) != len(queries):
            raise ValueError(f"Empty dataset or duplicate case ID: {item['id']}")
        if not all(query.query.strip() and query.relevant for query in queries):
            raise ValueError(f"Missing query or relevance judgments: {item['id']}")
        if item["root_kind"] == "fixture" and any(not case.relevant <= files.keys() for case in queries):
            raise ValueError(f"Fixture judgments refer to missing files: {item['id']}")
        if item["split"] not in {"tuning", "holdout"} or item["root_kind"] not in {"repo", "fixture"}:
            raise ValueError(f"Unsupported dataset split or root kind: {item['id']}")
        if item["root_kind"] == "repo" and any(not case.relevant <= set(paths) for case in queries):
            raise ValueError(f"Repository judgments are outside its registered sample: {item['id']}")
        datasets.append(Dataset(item["id"], item["split"], item["root_kind"], paths, files, queries))
    if len({item.id for item in datasets}) != len(datasets):
        raise ValueError("Dataset IDs must be unique.")
    if len({case.id for item in datasets for case in item.queries}) != sum(len(item.queries) for item in datasets):
        raise ValueError("Case IDs must not be reused across datasets.")
    if sum(len(item.queries) for item in datasets if item.split == "holdout") < 40:
        raise ValueError("The holdout must contain at least 40 independently labeled questions.")
    return tuple(datasets), hashlib.sha256(blob).hexdigest()


def evaluate(queries: Sequence[Query], ranker: Ranker) -> tuple[Ranking, ...]:
    rankings: list[Ranking] = []
    for query in queries:
        start = perf_counter()
        ranked = tuple(dict.fromkeys(ranker(query.query)))[:10]
        rankings.append(Ranking(query, ranked, (perf_counter() - start) * 1000))
    return tuple(rankings)


def metrics(rows: Sequence[Ranking]) -> dict[str, float | int | None]:
    singles = [row for row in rows if len(row.query.relevant) == 1]
    multi = [row for row in rows if len(row.query.relevant) >= 5]
    hits = [int(bool(row.files and row.files[0] in row.query.relevant)) for row in singles]
    reciprocal = [
        next((1 / position for position, path in enumerate(row.files, 1) if path in row.query.relevant), 0.0)
        for row in singles
    ]
    precision = [len(set(row.files[:5]) & row.query.relevant) / 5 for row in multi]
    recall = [len(set(row.files[:10]) & row.query.relevant) / len(row.query.relevant) for row in rows]
    latencies = sorted(row.latency_ms for row in rows)
    return {
        "hit_at_1": mean(hits) if hits else None,
        "mrr_at_10": mean(reciprocal) if reciprocal else None,
        "precision_at_5": mean(precision) if precision else None,
        "recall_at_10": mean(recall) if recall else None,
        "p95_ms": latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None,
        "single_relevant_queries": len(singles),
        "precision_queries": len(multi),
        "recall_queries": len(rows),
        "relevant_file_slots": sum(len(row.query.relevant) for row in rows),
    }


def reciprocal_rank_fusion(*rankings: Sequence[str]) -> list[str]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for index, path in enumerate(dict.fromkeys(ranking), 1):
            scores[path] = scores.get(path, 0.0) + 1 / (RRF_K + index)
    return sorted(scores, key=lambda path: (-scores[path], path))


def _fts_query(query: str) -> str:
    tokens = (token for token in re.findall(r"\w+", query.casefold()) if token not in _STOP_WORDS and len(token) > 2)
    return " OR ".join(f'"{token}"' for token in list(dict.fromkeys(tokens))[:18])


def _build_fts(connection: sqlite3.Connection, inventory: ProjectInventory) -> Ranker | None:
    try:
        connection.execute("CREATE VIRTUAL TABLE files USING fts5(path, body)")
    except sqlite3.OperationalError:
        return None

    def docs():
        for entry in inventory.snapshot.files:
            try:
                _, text = inventory.project_context.read_text_file(entry.path, max_chars=18_000)
            except (OSError, ValueError):
                continue
            yield entry.path, text

    connection.executemany("INSERT INTO files VALUES (?, ?)", docs())

    def rank(query: str) -> list[str]:
        expression = _fts_query(query)
        if not expression:
            return []
        return [
            str(row[0])
            for row in connection.execute(
                "SELECT path FROM files WHERE files MATCH ? ORDER BY bm25(files, 2.0, 1.0), path LIMIT 10",
                (expression,),
            )
        ]

    return rank


def _ranker(engine: RetrievalEngine) -> Ranker:
    def rank(query: str) -> list[str]:
        return engine.assemble(
            query=query, mode="programacion", active_context="", max_chunks=10, max_chars=12_000, max_tokens=3200
        ).selected_paths

    return rank


def _disk_bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


def _timed_build(name: str, builder: Callable[[], _T], resources: dict[str, dict[str, float]]) -> _T:
    wall, cpu = perf_counter(), process_time()
    value = builder()
    resources[name] = {"wall_ms": (perf_counter() - wall) * 1000, "cpu_ms": (process_time() - cpu) * 1000}
    return value


def _evaluate_dataset(
    dataset: Dataset, workspace: Path, scratch: Path, connection: sqlite3.Connection, *, baseline_only: bool
) -> tuple[dict[str, tuple[Ranking, ...]], dict[str, object]]:
    source_digest = hashlib.sha256()
    source_root = workspace
    workspace = scratch / "fixture"
    workspace.mkdir()
    if dataset.root_kind == "fixture":
        sources = [(name, source.encode("utf-8")) for name, source in sorted(dataset.files.items())]
    else:
        sources = []
        for name in dataset.paths:
            source_path = source_root / name
            if not source_path.resolve(strict=True).is_relative_to(source_root):
                raise ValueError(f"Repository sample is outside the workspace: {name}")
            sources.append((name, source_path.read_bytes()))
    for name, content in sources:
        source_digest.update(name.encode() + b"\0" + hashlib.sha256(content).digest())
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    metadata: dict[str, object] = {"source_sha256": source_digest.hexdigest(), "files": len(sources)}
    if any(not (workspace / path).is_file() for query in dataset.queries for path in query.relevant):
        raise ValueError(f"Corpus paths do not match this checkout: {dataset.id}")
    context = ProjectContextManager(
        workspace, ".nexo_data", data_dir_override=scratch / "index", discover_project_root=False
    )
    inventory = ProjectInventory(project_context=context, index_file=context.profile.index_file, max_file_chars=18_000)
    resources: dict[str, dict[str, float]] = {}
    _timed_build("inventory", lambda: inventory.refresh(force=True), resources)
    resources["inventory"]["disk_bytes"] = _disk_bytes(context.profile.data_dir)
    baseline = _ranker(RetrievalEngine(inventory))
    outputs = {"current": evaluate(dataset.queries, baseline)}
    if baseline_only:
        return outputs, {**metadata, "indexes": resources, "available_methods": list(outputs)}

    def graph_engine() -> RetrievalEngine | None:
        graph = build_code_graph(GraphConfig(graphrag_enabled=True), inventory)
        if graph is None:
            return None
        graph.build_timeout_seconds = 0
        graph.build_from_inventory(inventory)
        if not graph.is_ready():
            return None
        summarize_graph_communities(graph)
        return RetrievalEngine(inventory, code_graph=graph)

    graph = _timed_build("graph", graph_engine, resources)
    graph_rank = _ranker(graph) if graph is not None else None
    if graph_rank is not None:
        outputs["graph"] = evaluate(dataset.queries, graph_rank)
        resources["graph"]["disk_bytes"] = _disk_bytes(context.profile.data_dir / "graph")

    fts = _timed_build("fts5", lambda: _build_fts(connection, inventory), resources)
    if fts is not None:
        outputs["fts5"] = evaluate(dataset.queries, fts)
        page_count = connection.execute("PRAGMA page_count").fetchone()[0]
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        resources["fts5"]["memory_index_bytes"] = page_count * page_size
        outputs["rrf"] = evaluate(
            dataset.queries, lambda query: reciprocal_rank_fusion((graph_rank or baseline)(query), fts(query))
        )
    return outputs, {**metadata, "indexes": resources, "available_methods": list(outputs)}


def _selection_score(items: Sequence[Ranking]) -> tuple[float, float, float]:
    quality = metrics(items)
    return float(quality["recall_at_10"] or 0), float(quality["hit_at_1"] or 0), float(quality["mrr_at_10"] or 0)


def decide_method(tuning: dict[str, list[Ranking]], holdout: dict[str, list[Ranking]]) -> tuple[str, str]:
    base = "current"
    candidates = sorted(method for method in tuning if method in holdout and method != base)
    if base not in tuning or base not in holdout or not candidates:
        return base, "Insufficient comparison data; retain current retrieval."
    selected = max(candidates, key=lambda method: _selection_score(tuning[method]))
    if _selection_score(tuning[selected]) <= _selection_score(tuning[base]):
        return base, "No alternative improved tuning; retain current retrieval."
    selected_quality = metrics(holdout[selected])
    base_quality = metrics(holdout[base])
    for key in ("hit_at_1", "mrr_at_10", "precision_at_5", "recall_at_10"):
        previous, new = base_quality[key], selected_quality[key]
        if previous is not None and (new is None or new < previous):
            return base, f"{selected} regressed {key} on holdout; retain current retrieval."
    if _selection_score(holdout[selected]) <= _selection_score(holdout[base]):
        return base, "The tuning gain did not reproduce on holdout; retain current retrieval."
    return selected, "Tuning gain reproduced without a measured holdout regression."


def _serialize(rows: Sequence[Ranking]) -> list[dict[str, object]]:
    return [
        {
            "id": row.query.id,
            "query": row.query.query,
            "relevant": sorted(row.query.relevant),
            "ranked": list(row.files),
            "latency_ms": row.latency_ms,
        }
        for row in rows
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["structural"], default="structural")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--split", choices=["tuning", "holdout", "all"], default="all")
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--assert-thresholds", action="store_true")
    parser.add_argument("--output", type=Path, help="Write JSON evidence to this file.")
    args = parser.parse_args(argv)
    datasets, corpus_hash = load_corpus()
    pools: dict[str, dict[str, list[Ranking]]] = {"tuning": {}, "holdout": {}}
    dataset_results: dict[str, object] = {}
    for data in datasets:
        if args.split != "all" and args.split != data.split:
            continue
        with tempfile.TemporaryDirectory(prefix="nexo-rag-") as scratch, closing(sqlite3.connect(":memory:")) as conn:
            measured, resources = _evaluate_dataset(
                data, args.root.resolve(), Path(scratch), conn, baseline_only=args.baseline_only
            )
        dataset_results[data.id] = {"split": data.split, "cases": len(data.queries), **resources}
        for name, rows in measured.items():
            pools[data.split].setdefault(name, []).extend(rows)
    method, decision = decide_method(pools["tuning"], pools["holdout"])
    heldout_metrics = metrics(pools["holdout"].get(method, ()))
    thresholds_met = (
        int(heldout_metrics["recall_queries"] or 0) >= 40
        and float(heldout_metrics["precision_at_5"] or 0) >= 0.80
        and float(heldout_metrics["recall_at_10"] or 0) >= 0.85
    )
    report = {
        "mode": args.mode,
        "unit": "project relative file",
        "corpus_sha256": corpus_hash,
        "datasets": dataset_results,
        "rrf_k": RRF_K,
        "selection": {"method": method, "reason": decision, "thresholds_met": thresholds_met},
        "splits": {
            split: {name: {"metrics": metrics(rows), "judgments": _serialize(rows)} for name, rows in results.items()}
            for split, results in pools.items()
        },
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output is not None:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return int(args.assert_thresholds and not thresholds_met)


if __name__ == "__main__":
    raise SystemExit(main())
