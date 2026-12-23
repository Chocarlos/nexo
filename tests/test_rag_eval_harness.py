from __future__ import annotations

import json
from pathlib import Path

from benchmarks import rag_eval


def test_frozen_holdout_has_independent_queries_and_defensible_populations() -> None:
    datasets, digest = rag_eval.load_corpus()
    tuning = [dataset for dataset in datasets if dataset.split == "tuning"]
    holdout = [dataset for dataset in datasets if dataset.split == "holdout"]
    assert len(digest) == 64
    assert {dataset.root_kind for dataset in tuning} == {"repo"}
    assert {dataset.root_kind for dataset in holdout} == {"fixture"}
    assert sum(len(dataset.queries) for dataset in holdout) >= 40
    assert sum(len(case.relevant) >= 5 for dataset in holdout for case in dataset.queries) > 0
    assert all(case.relevant <= dataset.files.keys() for dataset in holdout for case in dataset.queries)


def test_metrics_keep_documented_denominators_for_single_and_multi_relevance() -> None:
    single = rag_eval.Query("q1", "a", frozenset({"one"}))
    multi = rag_eval.Query("q2", "b", frozenset({"a", "b", "c", "d", "e", "f"}))
    rows = (
        rag_eval.Ranking(single, ("noise", "one"), 3.0),
        rag_eval.Ranking(multi, ("a", "b", "x"), 9.0),
    )
    summary = rag_eval.metrics(rows)
    assert summary["hit_at_1"] == 0 and summary["mrr_at_10"] == 0.5
    assert summary["precision_at_5"] == 2 / 5
    assert summary["recall_at_10"] == (1 + 2 / 6) / 2
    assert summary["p95_ms"] == 9.0
    assert summary["relevant_file_slots"] == 7
    assert summary["precision_queries"] == 1 and summary["recall_queries"] == 2


def test_selection_does_not_adopt_a_tuning_gain_that_regresses_on_holdout() -> None:
    case = rag_eval.Query("q", "a", frozenset({"a"}))
    current = rag_eval.Ranking(case, ("a",), 1.0)
    miss = rag_eval.Ranking(case, ("b",), 1.0)
    name, reason = rag_eval.decide_method(
        {"current": [miss], "fts5": [current]}, {"current": [current], "fts5": [miss]}
    )
    assert name == "current" and "regressed" in reason


def test_fts_query_compiles_literal_tokens_and_rrf_deduplicates() -> None:
    assert rag_eval._fts_query('where is "station lease": expired?') == '"station" OR "lease" OR "expired"'
    assert rag_eval.reciprocal_rank_fusion(["x", "y", "y"], ["y", "z"])[0] == "y"


def test_holdout_baseline_emits_real_ranks_and_evidence_without_tuning(tmp_path: Path) -> None:
    destination = tmp_path / "result.json"
    result = rag_eval.main(
        ["--mode", "structural", "--baseline-only", "--split", "holdout", "--output", str(destination)]
    )
    assert result == 0
    report = json.loads(destination.read_text(encoding="utf-8"))
    assert report["splits"]["tuning"] == {}
    baseline = report["splits"]["holdout"]["current"]
    assert len(baseline["judgments"]) == baseline["metrics"]["recall_queries"] >= 40
    assert baseline["metrics"]["precision_queries"] > 0
    assert all("ranked" in item and "relevant" in item and item["latency_ms"] >= 0 for item in baseline["judgments"])
    assert report["datasets"]["metering-toolkit"]["indexes"]["inventory"]["disk_bytes"] > 0
