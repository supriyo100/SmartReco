"""Sweep the retrieval and ranking constants instead of picking them by taste.

    python -m evals.sweep fusion     # RRF k, and whether query trust helps
    python -m evals.sweep weights    # candidate ranker weight vectors
    python -m evals.sweep all

Two rules this file exists to enforce.

**A constant that was swept must say so.** `RRF_K` and the ranking weights are
the two places where a number was previously chosen and then defended in
prose. Prose is not evidence; this is.

**A sweep on six personas overfits, and the output says it out loud.** With a
12-course catalog and roughly five relevant courses per persona, a random draw
already scores ~0.61 nDCG@5 — the discriminative range is narrow and small
deltas are noise. So a configuration is only adopted here when the measured
win is corroborated by a mechanical reason it should win. The report prints
both, and any row without a mechanism is a row to distrust.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import sys

if not os.environ.get("EVAL_INHERIT_DB"):
    os.environ.setdefault("ENV", "test")
    os.environ.setdefault("SCHEDULER_ENABLED", "false")
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./data/eval_smartreco.db"

from evals import metrics  # noqa: E402
from evals.personas import RANKING_PERSONAS  # noqa: E402
from evals.replay import run_persona, seed_catalog  # noqa: E402

TOP_K = 5


async def _score(*, rrf_k=None, use_trust=True, weights=None) -> tuple[float, float]:
    """Mean nDCG@5 and mean diversity@5 over the labelled personas.

    Both, never one: a weight vector that wins nDCG by collapsing every set
    into one category has not improved anything (Learning.md §7.1).
    """
    ndcg, diversity = [], []
    for persona in RANKING_PERSONAS:
        result = await run_persona(persona, "smartreco", top_k=TOP_K,
                                   rrf_k=rrf_k, use_trust=use_trust,
                                   weights=weights)
        ndcg.append(metrics.ndcg_at_k(result["slugs"], persona.relevant, TOP_K))
        diversity.append(metrics.diversity_at_k(result["categories"], TOP_K))
    return (sum(ndcg) / len(ndcg), sum(diversity) / len(diversity))


def _table(headers, rows) -> str:
    widths = [max(len(str(h)), *(len(str(r[i])) for r in rows))
              for i, h in enumerate(headers)]
    head = "| " + " | ".join(str(h).ljust(widths[i]) for i, h in enumerate(headers)) + " |"
    rule = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    body = ["| " + " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)) + " |"
            for r in rows]
    return "\n".join([head, rule, *body])


async def sweep_fusion() -> None:
    """Does the damping constant matter, and does query trust earn its place?"""
    print("## Fusion\n")
    print("`k` damps the rank discount; `trust` weights each query by the "
          "reliability of the source that produced it (gap > role > goals > "
          "category).\n")

    rows = []
    for k in (3, 5, 10, 20, 40, 60):
        for use_trust in (False, True):
            ndcg, diversity = await _score(rrf_k=k, use_trust=use_trust)
            spread = (1.0 / (k + 1) - 1.0 / (k + 8)) / (1.0 / (k + 1))
            rows.append([k, "yes" if use_trust else "no", f"{ndcg:.4f}",
                         f"{diversity:.4f}", f"{spread:6.1%}"])
    print(_table(["k", "trust", "nDCG@5", "Diversity", "rank1-vs-rank8 spread"],
                 rows))
    print("\n`spread` is the mechanism, not a result: it is how much better "
          "rank 1 scores than rank 8 within one query at that k. At k=60 the "
          "fusion can barely tell them apart, so the fused score degenerates "
          "into a count of how many queries returned the course at all.\n")


# Candidate weight vectors. Each is a hypothesis with a stated reason, not a
# point in a grid search — a vector that wins without a reason is overfitting
# to six personas and will not survive a larger catalog.
CANDIDATES: dict[str, tuple[dict[str, float], str]] = {
    "current": (
        {"rrf": 0.40, "gap_match": 0.22, "interest_match": 0.16,
         "level_fit": 0.10, "rating_prior": 0.07, "graph_adjacency": 0.05},
        "shipped today",
    ),
    "interest_led": (
        {"rrf": 0.30, "gap_match": 0.20, "interest_match": 0.32,
         "level_fit": 0.10, "rating_prior": 0.05, "graph_adjacency": 0.03},
        "ablation: interest_match is the only term that earns its weight",
    ),
    "pool_not_rank": (
        {"rrf": 0.20, "gap_match": 0.22, "interest_match": 0.40,
         "level_fit": 0.10, "rating_prior": 0.05, "graph_adjacency": 0.03},
        "retrieval builds the pool; it should not also be 40% of the ranking",
    ),
    "no_graph": (
        {"rrf": 0.38, "gap_match": 0.23, "interest_match": 0.24,
         "level_fit": 0.10, "rating_prior": 0.05, "graph_adjacency": 0.00},
        "graph_adjacency cost the most in the ablation (+0.032 when dropped)",
    ),
    "interest_dominant": (
        {"rrf": 0.15, "gap_match": 0.15, "interest_match": 0.55,
         "level_fit": 0.08, "rating_prior": 0.04, "graph_adjacency": 0.03},
        "upper bound — how close is the full ranker to interest_only?",
    ),
}


async def sweep_weights() -> None:
    print("## Ranker weights\n")
    rows = []
    for name, (weights, reason) in CANDIDATES.items():
        assert abs(sum(weights.values()) - 1.0) < 1e-9, f"{name} does not sum to 1"
        ndcg, diversity = await _score(weights=weights)
        rows.append([name, f"{ndcg:.4f}", f"{diversity:.4f}", reason])
    rows.sort(key=lambda r: -float(r[1]))
    print(_table(["Vector", "nDCG@5", "Diversity", "Hypothesis"], rows))
    print("\nSix personas over a 12-course catalog. Treat a delta under ~0.02 "
          "as noise, and prefer the vector with a mechanism behind it over the "
          "one that merely tops the column.\n")


async def main_async(which: str) -> int:
    from app.db.models import Base
    from app.db.session import engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    if await seed_catalog() == 0:
        print("no active products", file=sys.stderr)
        return 2

    if which in ("fusion", "all"):
        await sweep_fusion()
    if which in ("weights", "all"):
        await sweep_weights()
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="sweep eval constants")
    parser.add_argument("which", nargs="?", default="all",
                        choices=["fusion", "weights", "all"])
    pathlib.Path("data").mkdir(exist_ok=True)
    return asyncio.run(main_async(parser.parse_args().which))


if __name__ == "__main__":
    raise SystemExit(main())
