"""Run every persona through every system and print the comparison.

    python -m evals.runner                  # lexical retrieval, no key needed
    python -m evals.runner --json           # machine-readable, for CI
    python -m evals.runner --ablate         # does each ranking weight earn it?
    python -m evals.runner --semantic       # real Chroma/Mesh retrieval
    python -m evals.runner --check          # non-zero exit if an expectation fails

This is the command every performance number in the README must be
reproducible from. If a number cannot be printed by this script, it does not
belong in the README — that rule is the whole reason the file exists.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import sys
from datetime import datetime, timezone

# The evaluator writes users, events and profiles. It must never do that to
# the development database — the same lesson tests/conftest.py records after a
# suite run left 36 fixture products in the dev catalog, visible on the browse
# page and in digest emails. Set before any `app.*` import, which is what
# binds the engine.
if not os.environ.get("EVAL_INHERIT_DB"):
    os.environ.setdefault("ENV", "test")
    os.environ.setdefault("SCHEDULER_ENABLED", "false")
    _EVAL_DB = pathlib.Path("data/eval_smartreco.db")
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///./{_EVAL_DB.as_posix()}"

from evals import metrics  # noqa: E402
from evals.baselines import ABLATIONS, SYSTEMS  # noqa: E402
from evals.personas import PERSONAS, RANKING_PERSONAS  # noqa: E402
from evals.replay import run_persona, seed_catalog  # noqa: E402

TOP_K = 5


async def _prepare(fresh: bool) -> int:
    from app.db.models import Base
    from app.db.session import engine

    if fresh and "eval_smartreco" in str(engine.url):
        for suffix in ("", "-wal", "-shm"):
            pathlib.Path("data/eval_smartreco.db" + suffix).unlink(missing_ok=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return await seed_catalog()


async def evaluate(systems: list[str], mode: str) -> dict:
    """Every persona × every system. Returns the full result document."""
    rows: list[dict] = []
    per_system_sets: dict[str, list[list[str]]] = {s: [] for s in systems}

    for system in systems:
        for persona in RANKING_PERSONAS:
            result = await run_persona(persona, system, top_k=TOP_K, mode=mode)
            scores = metrics.summarize(result["slugs"], result["categories"],
                                       persona.relevant, TOP_K)
            rows.append({**result, **scores})
            per_system_sets[system].append(result["slugs"])

    # The planner is measured on every persona, including the one that must
    # not trigger — that persona is the whole reason this section exists.
    planner: list[dict] = []
    for persona in PERSONAS.values():
        probe = await run_persona(persona, "smartreco", top_k=TOP_K, mode=mode)
        planner.append({
            "persona": persona.key,
            "events": len(persona.events),
            "would_trigger": probe["would_trigger"],
            "reason": probe["trigger_reason"],
            "top_interest": probe["top_interest"],
            "expected_no_trigger": bool(persona.expect.get("must_not_trigger")),
        })

    from evals.personas import ALL_SLUGS
    summary = {}
    for system in systems:
        mine = [r for r in rows if r["system"] == system]
        summary[system] = {
            "precision": _mean(r["precision"] for r in mine),
            "recall": _mean(r["recall"] for r in mine),
            "ndcg": _mean(r["ndcg"] for r in mine),
            "mrr": _mean(r["mrr"] for r in mine),
            "diversity": _mean(r["diversity"] for r in mine),
            "coverage": round(metrics.coverage(per_system_sets[system], ALL_SLUGS), 4),
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "retrieval_mode": mode.upper(),
        "top_k": TOP_K,
        "personas": len(RANKING_PERSONAS),
        "summary": summary,
        "rows": rows,
        "planner": planner,
    }


def _mean(values) -> float:
    values = list(values)
    return round(sum(values) / len(values), 4) if values else 0.0


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(str(h)), *(len(str(r[i])) for r in rows)) if rows
              else len(str(h)) for i, h in enumerate(headers)]
    line = "| " + " | ".join(str(h).ljust(widths[i]) for i, h in enumerate(headers)) + " |"
    rule = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    body = ["| " + " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)) + " |"
            for r in rows]
    return "\n".join([line, rule, *body])


def render(doc: dict) -> str:
    out: list[str] = []
    mode = doc["retrieval_mode"]
    out.append(f"# SmartReco evaluation — {doc['generated_at']}")
    out.append("")
    out.append(f"Retrieval: **{mode}** · k={doc['top_k']} · "
               f"{doc['personas']} labelled personas · labels declared in "
               f"`evals/personas.py` before any system ran.")
    if mode == "LEXICAL":
        out.append("")
        out.append("> `LEXICAL` measures the **ranker**, not retrieval quality: "
                   "candidates come from deterministic term overlap, not "
                   "embeddings. Re-run with `--semantic` for a retrieval number. "
                   "These two are never averaged together.")
    out.append("")
    out.append("## Systems")
    out.append("")
    # Ablation rows live in the same summary dict but belong to their own
    # table — mixing them here would read as eleven competing systems.
    out.append(_table(
        ["System", "P@5", "R@5", "nDCG@5", "MRR", "Diversity", "Coverage"],
        [[s, f"{v['precision']:.4f}", f"{v['recall']:.4f}", f"{v['ndcg']:.4f}",
          f"{v['mrr']:.4f}", f"{v['diversity']:.4f}", f"{v['coverage']:.4f}"]
         for s, v in doc["summary"].items() if not s.startswith("-")]))

    base = doc["summary"].get("rrf_only", {}).get("ndcg")
    mine = doc["summary"].get("smartreco", {}).get("ndcg")
    if base and mine:
        delta = (mine - base) / base * 100.0
        out.append("")
        out.append(f"SmartReco vs retrieval-only (`rrf_only`): "
                   f"**{delta:+.2f}%** nDCG@5. That gap is the behavioural "
                   f"ranker's entire contribution — everything else is shared.")

    out.append("")
    out.append("## Planner — when the expensive layer is allowed to run")
    out.append("")
    out.append(_table(
        ["Persona", "Events", "Would run", "Reason", "Top interest"],
        [[p["persona"], p["events"], "yes" if p["would_trigger"] else "NO",
          p["reason"], p["top_interest"] or "—"] for p in doc["planner"]]))

    suppressed = sum(1 for p in doc["planner"] if not p["would_trigger"])
    total_events = sum(p["events"] for p in doc["planner"])
    out.append("")
    out.append(f"{suppressed}/{len(doc['planner'])} personas produced **zero** "
               f"model calls across {total_events} replayed events. A system "
               f"calling an LLM per event would have made {total_events}.")

    out.append("")
    out.append("## Per persona (smartreco)")
    out.append("")
    out.append(_table(
        ["Persona", "P@5", "nDCG@5", "Diversity", "Returned"],
        [[r["persona"], f"{r['precision']:.4f}", f"{r['ndcg']:.4f}",
          f"{r['diversity']:.4f}", r["returned"]]
         for r in doc["rows"] if r["system"] == "smartreco"]))
    return "\n".join(out)


def render_ablation(doc: dict) -> str:
    full = doc["summary"]["smartreco"]["ndcg"]
    rows = []
    for system, values in doc["summary"].items():
        if not system.startswith("-"):
            continue
        delta = values["ndcg"] - full
        verdict = "earns it" if delta < -0.005 else "no measurable effect"
        rows.append([system[1:], f"{values['ndcg']:.4f}", f"{delta:+.4f}",
                     f"{values['diversity']:.4f}", verdict])
    rows.sort(key=lambda r: float(r[2]))
    return "\n".join([
        "## Ablation — does each weight earn its place?",
        "",
        f"Full ranker nDCG@5: **{full:.4f}**. Each row drops one term and "
        "renormalises the rest.",
        "",
        _table(["Term dropped", "nDCG@5", "delta", "Diversity", "Verdict"], rows),
        "",
        "A term whose removal changes nothing is a term whose weight is "
        "decoration. This table is what turns a weight from an assertion into "
        "a measurement.",
    ])


def check(doc: dict) -> list[str]:
    """Assertions the personas declare. Returns human-readable failures."""
    failures: list[str] = []
    by_key = {r["persona"]: r for r in doc["rows"] if r["system"] == "smartreco"}

    for persona in PERSONAS.values():
        expect = persona.expect
        row = by_key.get(persona.key)

        if expect.get("must_not_trigger"):
            entry = next(p for p in doc["planner"] if p["persona"] == persona.key)
            if entry["would_trigger"]:
                failures.append(
                    f"{persona.key}: planner fired ({entry['reason']}) but this "
                    "persona has no signal to justify a model call")
            continue
        if row is None:
            continue

        if "min_precision" in expect and row["precision"] < expect["min_precision"]:
            failures.append(f"{persona.key}: P@5 {row['precision']:.4f} < "
                            f"{expect['min_precision']}")
        if "min_ndcg" in expect and row["ndcg"] < expect["min_ndcg"]:
            failures.append(f"{persona.key}: nDCG@5 {row['ndcg']:.4f} < "
                            f"{expect['min_ndcg']}")
        if "max_price" in expect:
            over = [p for p in row["prices"] if p > expect['max_price']]
            if over:
                failures.append(f"{persona.key}: {len(over)} course(s) over the "
                                f"stated budget {expect['max_price']:.0f} — "
                                "budget is a filter, not a preference")
        if "must_include_categories" in expect:
            missing = set(expect["must_include_categories"]) - set(row["categories"])
            if missing:
                failures.append(f"{persona.key}: {sorted(missing)} absent from the "
                                "set — a blended query would fail exactly here")
        if "forbidden_in_top" in expect:
            n, banned = expect["forbidden_in_top"]
            hit = set(row["slugs"][:n]) & set(banned)
            if hit:
                failures.append(f"{persona.key}: {sorted(hit)} in the top {n}")
        if "top_interest_category" in expect:
            if row["top_interest"] != expect["top_interest_category"]:
                failures.append(
                    f"{persona.key}: top interest is {row['top_interest']!r}, "
                    f"expected {expect['top_interest_category']!r} — the "
                    "behavioural signal lost to the stated one")
    return failures


async def main_async(args: argparse.Namespace) -> int:
    count = await _prepare(fresh=not args.reuse_db)
    if count == 0:
        print("no active products — check the catalog path", file=sys.stderr)
        return 2

    systems = list(SYSTEMS) + (ABLATIONS if args.ablate else [])
    mode = "semantic" if args.semantic else "lexical"
    doc = await evaluate(systems, mode)
    doc["catalog_size"] = count

    failures = check(doc)
    doc["failures"] = failures

    if args.json:
        print(json.dumps(doc, indent=2, default=str))
    else:
        print(render(doc))
        if args.ablate:
            print()
            print(render_ablation(doc))
        if failures:
            print("\n## Failed expectations\n")
            for failure in failures:
                print(f"- {failure}")
        else:
            print("\nAll declared persona expectations hold.")

    return 1 if (failures and args.check) else 0


def main() -> int:
    # The default Windows console is cp1252 and cannot encode the em dashes
    # and middots this report uses — the same trap `app.db.init_db` hits with
    # its check mark. A report that crashes on the box it is meant to be run
    # on is not a report, so force the stream rather than asking every reader
    # to set PYTHONIOENCODING first.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="SmartReco evaluation harness")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--ablate", action="store_true",
                        help="also drop each ranking term in turn")
    parser.add_argument("--semantic", action="store_true",
                        help="use real hybrid retrieval (needs an embedded Chroma)")
    parser.add_argument("--check", action="store_true",
                        help="exit non-zero if a persona expectation fails")
    parser.add_argument("--reuse-db", action="store_true",
                        help="keep the eval database between runs")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
