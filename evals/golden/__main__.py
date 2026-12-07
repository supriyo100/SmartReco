"""python -m evals.golden [--catalog synthetic|original] [--check] [--json] [--judge] [--langfuse]

Five retrieval systems, each scored on the same hand-labelled queries:

    lexical               Postgres full text only (ts_rank_cd)
    vector                pgvector nearest chunks only
    hybrid+fusion         both, fused by RRF, no re-ranking
    hybrid+heuristic      + the lexical pair-feature re-ranker
    hybrid+cross_encoder  + the MiniLM cross-encoder
    sparse                SPLADE learned-sparse vectors only
    hybrid3+fusion        full text + dense + SPLADE, fused by RRF, no re-ranking
    hybrid3+cross_encoder + the MiniLM cross-encoder

`hybrid+*` fuse two retrievers (sparse=False); `hybrid3+*` add SPLADE
(sparse=True). Which one production runs is settings.RAG_SPARSE.

Metrics, over the in-domain rows: Recall@3/@5 (gain > 0 counts as relevant),
nDCG@3/@5 on the 0-3 grades, MRR. Out-of-domain rows ("ood") have no relevant
course; a system gets them right by abstaining — lexical by returning nothing,
the cross-encoder by a top score below `ood_score_floor`. The fusion and
heuristic systems have no calibrated score to abstain on, so they report n/a.

`--check` is the CI gate: exit 1 when any metric in thresholds.json "floors"
is below its floor. `--results FILE` re-checks a saved run without a database.

The evaluation writes to a database whose name ends in `_test` (evals/_db.py)
and rebuilds its schema, exactly like the test suite.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import statistics
import sys
import time

from evals.metrics import mrr, ndcg_at_k, recall_at_k

HERE = pathlib.Path(__file__).parent
RESULTS = HERE.parent / "results" / "latest.json"
THRESHOLDS = HERE / "thresholds.json"
QUERIES = {"synthetic": HERE / "queries.jsonl", "original": HERE / "queries_original.jsonl"}
CATALOG_DIRS = {"synthetic": "data/synthetic", "original": "data/data_1"}
SYSTEMS = ["lexical", "vector", "sparse", "hybrid+fusion", "hybrid+heuristic",
           "hybrid+cross_encoder", "hybrid3+fusion", "hybrid3+cross_encoder"]
CROSS_ENCODER_SYSTEMS = {"hybrid+cross_encoder", "hybrid3+cross_encoder"}
METRICS = ["recall@3", "recall@5", "ndcg@3", "ndcg@5", "mrr", "ood_precision", "p50_ms"]
K = 5


def load_rows(catalog: str) -> list[dict]:
    lines = QUERIES[catalog].read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def score_row(ranked: list[str], relevant: dict[str, int]) -> dict[str, float]:
    rel = {s for s, g in relevant.items() if g > 0}
    gains = {s: float(g) for s, g in relevant.items()}
    return {"recall@3": recall_at_k(ranked, rel, 3), "recall@5": recall_at_k(ranked, rel, 5),
            "ndcg@3": ndcg_at_k(ranked, gains, 3), "ndcg@5": ndcg_at_k(ranked, gains, 5),
            "mrr": mrr(ranked, rel)}


def aggregate(per_row: list[dict], rows: list[dict], floor: float) -> dict:
    """per_row[i] = {"ranked", "top_score", "ms"} for rows[i] under one system."""
    system = per_row[0]["system"] if per_row else ""
    in_dom = [(r, o) for r, o in zip(rows, per_row, strict=True) if "ood" not in r["tags"]]
    ood = [(r, o) for r, o in zip(rows, per_row, strict=True) if "ood" in r["tags"]]
    scored = [score_row(o["ranked"], r["relevant"]) for r, o in in_dom]
    out: dict[str, float | None] = {
        m: round(statistics.fmean(s[m] for s in scored), 4) if scored else 0.0
        for m in ("recall@3", "recall@5", "ndcg@3", "ndcg@5", "mrr")}

    def abstains(o: dict) -> bool | None:
        if system == "lexical":
            return not o["ranked"]
        if system in CROSS_ENCODER_SYSTEMS:
            return o["top_score"] is None or o["top_score"] < floor
        return None

    verdicts = [abstains(o) for _, o in ood]
    out["ood_precision"] = (round(sum(verdicts) / len(verdicts), 4)
                            if ood and None not in verdicts else None)
    false_abstain = [abstains(o) for _, o in in_dom]
    out["false_abstain"] = (round(sum(false_abstain) / len(false_abstain), 4)
                            if in_dom and None not in false_abstain else None)
    out["p50_ms"] = round(statistics.median(o["ms"] for o in per_row), 1) if per_row else 0.0
    by_tag: dict[str, list[float]] = {}
    for (r, _), s in zip(in_dom, scored, strict=True):
        for t in r["tags"]:
            by_tag.setdefault(t, []).append(s["ndcg@5"])
    out["ndcg@5_by_tag"] = {t: round(statistics.fmean(v), 4) for t, v in sorted(by_tag.items())}
    return out


async def _run_one(db, system: str, query: str, slug_of: dict[int, str]) -> dict:
    from app.rag.search import lexical_ids, search, sparse_ids, vector_ids

    t0 = time.perf_counter()
    top_score = None
    if system == "lexical":
        ranked = [slug_of[i] for i in await lexical_ids(db, query, limit=K)]
    elif system == "vector":
        ranked = [slug_of[i] for i in await vector_ids(db, query, limit=K)]
    elif system == "sparse":
        ranked = [slug_of[i] for i in await sparse_ids(db, query, limit=K)]
    else:
        fusion, mode = system.split("+", 1)
        res = await search(query, top_k=K, mode=mode, db=db, sparse=fusion == "hybrid3")
        if res.mode_used != mode:
            raise SystemExit(f"{system}: re-ranker degraded to {res.mode_used}")
        ranked = [p.slug for p in res.products]
        top_score = res.scores[0] if res.scores else None
    return {"system": system, "ranked": ranked, "top_score": top_score,
            "ms": (time.perf_counter() - t0) * 1000}


async def evaluate(catalog: str, rows: list[dict], floor: float) -> tuple[dict, dict]:
    """Returns (results doc, raw per-system per-row output). Call prepare_db()
    first, outside the event loop (Alembic's env runs its own asyncio.run)."""
    from sqlalchemy import select

    from app.db.models import Product
    from app.db.session import session_scope
    from app.rag.ingest import ingest

    async with session_scope() as db:
        n = await ingest(db, CATALOG_DIRS[catalog])
        await db.commit()
    print(f"ingested {n} courses ({catalog})", file=sys.stderr)

    raw: dict[str, list[dict]] = {}
    async with session_scope() as db:
        slug_of = {p.id: p.slug for p in (await db.execute(select(Product))).scalars()}
        await _run_one(db, "hybrid+cross_encoder", "warm up the models", slug_of)
        for system in SYSTEMS:
            raw[system] = [await _run_one(db, system, r["query"], slug_of) for r in rows]

    in_tops = [o["top_score"] for r, o in zip(rows, raw["hybrid+cross_encoder"], strict=True)
               if "ood" not in r["tags"] and o["top_score"] is not None]
    ood_tops = [o["top_score"] for r, o in zip(rows, raw["hybrid+cross_encoder"], strict=True)
                if "ood" in r["tags"] and o["top_score"] is not None]
    doc = {
        "catalog": catalog, "queries": len(rows), "k": K, "ood_score_floor": floor,
        "systems": {s: aggregate(raw[s], rows, floor) for s in SYSTEMS},
        "cross_encoder_top_score": {
            "in_domain_min": round(min(in_tops), 3) if in_tops else None,
            "in_domain_p10": round(sorted(in_tops)[len(in_tops) // 10], 3) if in_tops else None,
            "ood_max": round(max(ood_tops), 3) if ood_tops else None},
        # Per-row cross-encoder output: what to read when a metric moves, and
        # what the OOD floor is calibrated from.
        "rows": [{"id": r["id"], "tags": r["tags"], "ranked": o["ranked"],
                  "top_score": None if o["top_score"] is None else round(o["top_score"], 3)}
                 for r, o in zip(rows, raw["hybrid+cross_encoder"], strict=True)],
    }
    return doc, raw


def prepare_db() -> None:
    from evals import _db

    _db.reset_schema(_db.configure())


async def judge(rows: list[dict], raw: dict, catalog: str) -> dict | None:
    """LLM-as-judge on the cross-encoder's top 3: how often does a model's 0-3
    grade agree with the human label? Disagreements are worth reading — either
    the label or the ranking is wrong. Needs a provider key; None without one."""
    from pydantic import BaseModel, Field

    from app.harness.llm import NoProviderAvailable, complete
    from app.harness.prompts import get_prompt

    class _Grade(BaseModel):
        slug: str
        grade: int = Field(ge=0, le=3)

    class Grades(BaseModel):
        grades: list[_Grade]

    exact = within1 = total = 0
    for r, o in zip(rows, raw["hybrid+cross_encoder"], strict=True):
        if "ood" in r["tags"] or not o["ranked"]:
            continue
        top = o["ranked"][:3]
        msg = f"REQUEST: {r['query']}\n\nCOURSES (slugs):\n" + "\n".join(top)
        try:
            res = await complete(kind="golden_judge", model_tier="fast", principal=None,
                                 messages=[{"role": "user", "content": msg}],
                                 prompt=get_prompt("golden_judge"), response_model=Grades,
                                 temperature=0)
        except NoProviderAvailable:
            return None
        for g in res.parsed.grades:
            if g.slug in top:
                label = r["relevant"].get(g.slug, 0)
                total += 1
                exact += g.grade == label
                within1 += abs(g.grade - label) <= 1
    if not total:
        return None
    return {"judged": total, "exact_agreement": round(exact / total, 4),
            "within_one": round(within1 / total, 4)}


def check(doc: dict, thresholds: dict) -> list[str]:
    failures = []
    for system, floors in thresholds.get("floors", {}).items():
        got = doc.get("systems", {}).get(system, {})
        for metric, floor in floors.items():
            value = got.get(metric)
            if value is None or value < floor:
                failures.append(f"{system} {metric} = {value} < floor {floor}")
    return failures


def render(doc: dict) -> str:
    def cell(v):
        return "n/a" if v is None else (f"{v:.1f}" if isinstance(v, float) and v > 1 else
                                        f"{v:.3f}" if isinstance(v, float) else str(v))

    head = ["system", *METRICS]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for s in SYSTEMS:
        m = doc["systems"].get(s, {})
        lines.append("| " + " | ".join([s, *(cell(m.get(k)) for k in METRICS)]) + " |")
    tags = sorted({t for m in doc["systems"].values() for t in m.get("ndcg@5_by_tag", {})})
    if tags:
        lines += ["", "nDCG@5 by query type", "",
                  "| system | " + " | ".join(tags) + " |", "|" + "---|" * (len(tags) + 1)]
        for s in SYSTEMS:
            bt = doc["systems"].get(s, {}).get("ndcg@5_by_tag", {})
            lines.append("| " + " | ".join([s, *(cell(bt.get(t)) for t in tags)]) + " |")
    ce = doc.get("cross_encoder_top_score")
    if ce:
        lines += ["", f"cross-encoder top score: in-domain min {ce['in_domain_min']}, "
                      f"p10 {ce['in_domain_p10']}; out-of-domain max {ce['ood_max']}; "
                      f"floor {doc['ood_score_floor']}; in-domain queries wrongly abstained: "
                      f"{cell(doc['systems']['hybrid+cross_encoder'].get('false_abstain'))}"]
    if doc.get("judge"):
        j = doc["judge"]
        lines += [f"LLM judge on top-3: exact {j['exact_agreement']:.2f}, "
                  f"within one grade {j['within_one']:.2f} (n={j['judged']})"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.golden", description=__doc__.split("\n")[0])
    p.add_argument("--catalog", choices=sorted(QUERIES), default="synthetic")
    p.add_argument("--check", action="store_true", help="exit 1 below a floor")
    p.add_argument("--json", action="store_true", help="print the results document")
    p.add_argument("--judge", action="store_true", help="LLM-as-judge agreement (needs a key)")
    p.add_argument("--langfuse", action="store_true", help="push dataset + scores to Langfuse")
    p.add_argument("--results", type=pathlib.Path, help="check a saved run; no database")
    p.add_argument("--thresholds", type=pathlib.Path, default=THRESHOLDS)
    args = p.parse_args(argv)

    thresholds = json.loads(args.thresholds.read_text(encoding="utf-8"))
    rows = load_rows(args.catalog)
    if args.results:
        doc = json.loads(args.results.read_text(encoding="utf-8"))
    else:
        if args.judge:
            import os
            os.environ.setdefault("ENV", "eval")       # ENV=test disables every provider
        prepare_db()
        doc, raw = asyncio.run(_evaluate_all(args, rows, thresholds))
        out = RESULTS if args.catalog == "synthetic" else RESULTS.with_name("latest_original.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(doc, indent=2) if args.json else render(doc))
    if args.check:
        if doc.get("catalog") != "synthetic":
            print("--check gates the synthetic catalog only", file=sys.stderr)
            return 0
        failures = check(doc, thresholds)
        for f in failures:
            print("FAIL", f, file=sys.stderr)
        return 1 if failures else 0
    return 0


async def _evaluate_all(args, rows, thresholds) -> tuple[dict, dict]:
    doc, raw = await evaluate(args.catalog, rows, float(thresholds.get("ood_score_floor", 0.0)))
    if args.judge:
        doc["judge"] = await judge(rows, raw, args.catalog)
    if args.langfuse:
        from evals.golden.langfuse_sync import push
        push(rows, doc)
    return doc, raw


if __name__ == "__main__":
    raise SystemExit(main())
