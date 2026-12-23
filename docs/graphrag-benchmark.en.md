# GraphRAG benchmark / architectural retrieval

🌐 [Español](graphrag-benchmark.md) · **English**

Reproducible with: `python benchmarks/bench_retrieval.py [--json out.json --md out.md]`.
Validated by `tests/test_bench_retrieval.py`. Local, with no network or model.

## Question

The audit asks to measure whether architectural queries such as "which modules
depend on `risk_policy.py`" improve with the code graph compared with traditional
lexical/BFS retrieval (View B).

## Method (fixed 2026-10-24, issue #0053)

- **Ground truth**: the REAL importers of the target module, parsed with exact AST
  (`import` / `from`-imports, relative ones included). Deterministic.
- **Guaranteed fresh inventory**: `refresh(force=True)` performs a full re-index.
  The incremental refresh reuses entries from the `.chatbot_data` index when the
  mtime is unchanged; on a checkout with a stale index the graph was built
  incomplete and the metrics dropped (0.20/0.067) with no graph change at all.
- **Aligned scored metric**: `CodeKnowledgeGraph.get_import_dependents`
  (IMPORTS edges only) against a pure-importer ground truth.
  `get_dependents` (heuristic IMPORTS+CALLS, the View C impact primitive) is
  reported as a supplementary unscored count: it measures something else (real
  dependents including calls) and is not comparable against the importer ground
  truth.
- **Lexical baseline**: files whose text contains the module token (what a
  word-based grep/retrieval would give), noisy because of substrings/comments.
- Precision, recall and latency of each method are reported against the ground
  truth.

## Fixes included (why the numbers changed)

1. **Stale inventory**: earlier runs on the main checkout reused the incremental
   `.chatbot_data` index (partial/outdated) and produced precision 0.20 / recall
   0.067. With a full re-index the same graph, with no code change, measures
   1.0/1.0.
2. **Ground-truth false positive**: the previous regex pattern crossed lines
   (`\s` also matches `\n`) and counted as an importer of `risk_policy` a file
   that only assigned a like-named variable (`risk_policy = getattr(...)`),
   inflating the GT from 26 to 27 and unfairly hurting recall. The GT is now
   parsed with AST.
3. **Misaligned metric**: `get_dependents` adds heuristic CALLS edges (right for
   pre-patch impact, biased as a stand-in for "who imports"). The scored metric
   uses the IMPORTS scope; View C keeps `get_dependents`.

## Measured result (this repo, 2026-10-24, NetworkXBackend backend)

| Method | Precision (avg) | Recall (avg) | Latency ms (avg) |
|---|---:|---:|---:|
| Graph (`get_import_dependents`) | **1.0** | **1.0** | ~1.7 |
| Lexical (baseline) | 0.42 | 1.0 | ~272 |

Per query the graph scores 1.0/1.0 on all five; the lexical method drops to
0.11–0.67 depending on how generic the token is (same recall: every importing
file mentions the token). The "real dependents" (imports+calls) match the
importers on all five queries of this repository: at file level, whoever calls
also imports.

View C: changing `nexo/jobs.py` affects 114 direct dependents and 61 tests
(CRITICAL risk) in ~7 ms.

## Recommendation (honest, evidence-based)

- **View A (structural substrate) ON**: it already is by default
  (`NEXO_GRAPH_ENABLED=1`) and provides precise, cheap dependents. Keep it.
- **View C (pre-patch impact)**: useful and cheap; already integrated.
- **GraphRAG (View B, LLM community layer) can stay OFF by default**
  (`NEXO_GRAPHRAG_ENABLED=0`): the value shown here (precise dependents) comes from
  the structural substrate at no model cost. Turning GraphRAG ON only helps when
  natural-language architectural summaries are needed for the
  `architecture`/`function` intents; it is a model cost the operator can enable
  explicitly. There is no evidence to force it ON by default.

The figures are reproducible; if the graph or the repo change, re-running the
benchmark updates the recommendation (the decision logic lives in
`_recommendation`).
