# Evaluation

![eval pipeline](assets/eval-pipeline.svg)

There are two evaluations, and both run in CI:

| | Golden set (`evals/golden`) | Persona replay (`evals/runner.py`) |
|---|---|---|
| Measures | retrieval quality per query | the full recommendation pipeline per simulated user |
| Labels | graded relevance 0–3 per course | declared expectations per persona |
| Gate | `--check` against `thresholds.json` floors | `--check`: every declared expectation holds |

## The golden set

The files are `evals/golden/queries.jsonl` (44 rows, synthetic catalog) and
`queries_original.jsonl` (10 rows, the 12 original courses):

```json
{"id": "pa01", "query": "stop my chatbot from leaking customer data or getting jailbroken",
 "relevant": {"securing-llm-applications-essentials": 3, "securing-llm-applications-deep-dive": 3,
              "evaluating-and-red-teaming-agents-essentials": 2, "...": 2},
 "tags": ["paraphrase"]}
```

**Grades:**

| Grade | Meaning |
|---|---|
| 3 | exactly the topic (and level, if one was asked for) |
| 2 | right topic but wrong level, or a close sibling |
| 1 | adjacent: reasonable to also show |
| unlisted | 0 |

**Query types:**

| Type | Count | Tests |
|---|---|---|
| `exact` | 14 | tool and course names |
| `paraphrase` | 15 | intent without the course's words |
| `skill_gap` | 5 | "I am X, I want to become Y" |
| `level` | 5 | the level word must matter |
| `ood` | 5 | nothing in the catalog fits |

A test (`tests/test_golden_metrics.py`) checks that every labelled slug exists in the catalog,
so a typo cannot silently count as a miss forever.

## Systems and metrics

| System | Pipeline |
|---|---|
| `lexical` | `lexical_ids` only |
| `vector` | `vector_ids` only |
| `sparse` | `sparse_ids` (SPLADE) only |
| `hybrid+fusion` | RRF, no re-rank |
| `hybrid+heuristic` | RRF + feature re-ranker |
| `hybrid+cross_encoder` | RRF + MiniLM (production default) |
| `hybrid3+fusion` | lexical + vector + SPLADE, RRF, no re-rank |
| `hybrid3+cross_encoder` | lexical + vector + SPLADE, RRF + MiniLM (`RAG_SPARSE=true`) |

**Metrics.** These are computed over the in-domain rows:

- Recall@3/@5 (a grade above 0 counts as relevant)
- nDCG@3/@5 on the 0–3 grades
- MRR
- p50 latency

The metric functions are pure and covered by hand-computed tests.

**Out-of-domain precision.** An `ood` row counts as correct when the system abstains: lexical
returns nothing, or the cross-encoder's top score falls below `ood_score_floor`. **The
false-abstain rate** is the same test applied to in-domain rows. The floor (−4.0) was
calibrated from the per-row top scores saved in `latest.json`:

| | Top score |
|---|---|
| Highest out-of-domain query | −6.58 |
| In-domain p10 | −2.64 |
| Two in-domain paraphrase outliers | −6.59, −10.74 |

## Results (synthetic, 162 courses, k = 5, laptop CPU, 2026-12-07)

| system | recall@3 | recall@5 | ndcg@3 | ndcg@5 | mrr | ood_precision | p50_ms |
|---|---|---|---|---|---|---|---|
| lexical | 0.562 | 0.600 | 0.703 | 0.686 | 0.808 | 0.400 | 1.000 |
| vector | 0.652 | 0.722 | 0.819 | 0.809 | 0.925 | n/a | 55.9 |
| sparse | 0.634 | 0.687 | 0.790 | 0.772 | 0.885 | n/a | 24.1 |
| hybrid+fusion | 0.607 | 0.691 | 0.750 | 0.755 | 0.856 | n/a | 52.2 |
| hybrid+heuristic | 0.559 | 0.645 | 0.734 | 0.736 | 0.837 | n/a | 52.2 |
| hybrid+cross_encoder | 0.621 | 0.718 | 0.782 | 0.790 | 0.899 | 1.000 | 269.7 |
| hybrid3+fusion | 0.626 | 0.724 | 0.761 | 0.778 | 0.861 | n/a | 75.9 |
| hybrid3+cross_encoder | 0.621 | 0.717 | 0.791 | 0.795 | 0.916 | 1.000 | 300.8 |

Relevance numbers are deterministic; `p50_ms` varies between runs and machines.

**Original catalog** (12 courses, 10 queries; reported, not gated):

| System | nDCG@5 |
|---|---|
| lexical | 0.885 |
| vector | 0.936 |
| fusion | 0.922 |
| heuristic | 0.893 |
| cross-encoder | 0.939 |

With 12 courses, almost any system finds the right one.

**Honest findings:**

1. **The re-ranker beats fusion** (+0.035 nDCG@5, +0.043 MRR).
2. **Vector-only beats hybrid on this catalog.** The OR-tsquery adds noise on sentence-like
   queries.
3. **The cross-encoder is weakest on level queries.** MS MARCO does not model course level.
4. **SPLADE is a marginal addition.** As a third RRF list under the cross-encoder it moves
   nDCG@5 0.790 → 0.795 and MRR 0.899 → 0.916 with recall unchanged, for +31 ms p50. On 44
   queries that is within noise, so `RAG_SPARSE` stays off by default.

None of these was tuned away. The labels stayed fixed after the first run.

## The CI gate

`thresholds.json` holds measured metrics minus 0.03 for two systems: `hybrid+cross_encoder`
(the default) and `hybrid3+cross_encoder` (SPLADE on), so the opt-in path is gated too.
`make eval-check` (`python -m evals.golden --check`) exits 1 if any of them falls below its
floor. To check a saved run without a database:

```bash
python -m evals.golden --check --results evals/results/latest.json
```

The CI `eval` job uploads `latest.json` as an artifact and writes the table to the job
summary.

## Options

| Flag | Effect |
|---|---|
| `--catalog original` | the 10-query set on the original courses |
| `--json` | print the results document instead of the table |
| `--judge` | LLM-as-judge grades the cross-encoder's top 3; reports exact and within-one agreement with the labels (needs `PRIMARY_API_KEY`) |
| `--langfuse` | dataset `smartreco-golden-<catalog>` plus a `golden-eval` trace with one score per system × metric |

## Caveat

The labels were drafted by the AI assistant that helped build the project, from course titles
and levels. They are committed for review. Treat the absolute numbers as provisional, and the
*relative* ordering of systems as the finding.
