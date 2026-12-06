"""retrieve node — turn what we know about a user into candidate courses.

Multi-query, not one blended query (arch §3.1). A user interested in both RAG
and MLOps has an average vector that points at neither, so a single query
returns the courses nearest that meaningless midpoint. Running one query per
signal and fusing the ranked lists with RRF keeps both interests represented —
this is the design the `two_interests` eval persona exists to check.

Query sources, in descending trust:

  1. ATS gaps — the most specific thing we have. "Missing langgraph for
     Agentic AI Engineer" is a retrieval query that finds the exact course
     that closes it.
  2. Target role and stated goals — what they say they want.
  3. Behavioral categories — what they actually read.
  4. Declared skills — weakest, because a skill they already have is a reason
     NOT to recommend a course about it. Used only to break ties, never alone.

Retrieval is hybrid (Chroma + FTS5) and reuses `app.chat.retrieval`, so the
recommendation surface and the chat advisor cannot drift apart in what they
consider retrievable.
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from app.db.models import Product, ResumeAnalysis, UserProfile
from app.db.session import async_session

log = logging.getLogger("agent.retrieve")

# Per-query candidates, and the ceiling on how many queries we run. Each query
# is one retrieval round; the cap is what keeps a rich profile from turning
# into a dozen round trips.
PER_QUERY = 8
MAX_QUERIES = 5

# RRF damping. The canonical k=60 comes from Cormack et al. (2009), fusing
# TREC runs of ~1000 documents — at that length the 1/(k+rank) curve is
# meaningfully steep across the ranks that matter. Over a 12-course catalog
# retrieved 8 deep it is nearly flat: 1/61 = .01639 at rank 1 against
# 1/68 = .01471 at rank 8, a 10% spread. Fused across five queries that
# difference is swamped, and the fused score stops measuring "how well did
# this rank" and starts measuring "how many queries returned it at all" —
# which is a popularity signal wearing a relevance costume, and exactly what
# the ablation caught.
#
# k=10 restores the discount: 1/11 = .0909 against 1/18 = .0556, a 39% spread.
# Rule of thumb is k on the order of the list length, not three orders above
# it. Swept in evals/sweep.py rather than picked by taste.
RRF_K = 10

# Query trust — TESTED AND REJECTED. Left uniform deliberately.
#
# The docstring below ranks these sources in descending trust (gaps > role >
# goals > behaviour), so weighting each query's fusion contribution by that
# ordering looked like free precision. Measured, it cost 0.06 nDCG@5 at every
# damping constant swept (`python -m evals.sweep fusion`), and the mechanism
# is legible in hindsight: the ordering boosts gap queries and suppresses
# behavioural ones, while the ablation shows `interest_match` is the only
# ranking term that earns its weight and `gap_match` is the one that hurts.
# The trust ordering is upside down relative to what this catalog rewards.
#
# Not deleted, because the tagging is genuinely useful — `facts["query_sources"]`
# now answers "which signal retrieved this course" on every run — and because
# a bigger catalog with denser resume gaps may well flip the result. Re-run
# the sweep before changing a number here; do not reason about it in prose.
TRUST = {"gap": 1.0, "role": 1.0, "goals": 1.0, "category": 1.0}


async def build_queries(user_id: int) -> tuple[list[dict], dict]:
    """The queries to run, plus the facts the ranker will need.

    Each query is returned tagged with the source it came from and that
    source's trust weight — `{"text", "source", "trust"}`. The provenance is
    known here and was previously thrown away at the return statement, which
    is what left the fusion unable to tell evidence from inference.

    Returned together because both come from the same three rows, and reading
    them twice would double the DB work on the agent's critical path.
    """
    async with async_session() as s:
        profile = (await s.execute(
            select(UserProfile).where(UserProfile.user_id == user_id)
        )).scalar_one_or_none()
        ats = (await s.execute(
            select(ResumeAnalysis)
            .where(ResumeAnalysis.user_id == user_id,
                   ResumeAnalysis.is_current.is_(True))
            .order_by(ResumeAnalysis.created_at.desc())
        )).scalars().first()

    facts = {
        "target_role": (getattr(profile, "target_role", "") or "").strip(),
        "goals": (getattr(profile, "goals", "") or "").strip(),
        "skills": list(getattr(profile, "skills", []) or []),
        "interests": dict(getattr(profile, "interests", {}) or {}),
        "budget_max": getattr(profile, "budget_max", None),
        "experience_years": getattr(profile, "experience_years", None),
        "missing_skills": list(getattr(ats, "missing_skills", []) or []),
        "ats_score": getattr(ats, "ats_score", None),
        "ats_role": (getattr(ats, "target_role", "") or ""),
        "events_seen": getattr(profile, "events_seen", 0) or 0,
    }

    # Insertion order is the round-robin order below, and therefore decides
    # what survives the MAX_QUERIES cut for a rich profile. Behaviour goes
    # first because the ablation says so: `interest_match` is the term that
    # earns its weight and `gap_match` is the one that does not, so when a
    # profile produces more queries than the budget allows, the second
    # behavioural category is worth more than the second gap pair. This
    # ordering is a measurement, not a preference — re-derive it from
    # `python -m evals.runner --ablate` before changing it.
    by_source: dict[str, list[str]] = {"category": [], "gap": [], "role": [],
                                       "goals": []}

    # 1. The gap list, in pairs. One query per skill would burn the budget on
    #    near-duplicates; pairing keeps each query specific while covering more
    #    of the list.
    #
    #    The target role is deliberately NOT appended. It used to be, and it
    #    made every gap query a near-copy of the role query: for a user with
    #    two gap pairs, four of five queries then contained "Generative AI
    #    Engineer", retrieval returned the same role-shaped courses for all of
    #    them, and the fusion read that agreement as relevance. A multi-query
    #    design whose queries all say the same thing has collapsed back into
    #    the single blended query it exists to avoid. The gap terms are
    #    already the most specific strings we have.
    gaps = facts["missing_skills"][:6]
    for i in range(0, min(len(gaps), 4), 2):
        by_source["gap"].append(" ".join(gaps[i:i + 2]))

    # 2. What they said they want.
    if facts["target_role"]:
        by_source["role"].append(f"{facts['target_role']} course")
    if facts["goals"]:
        by_source["goals"].append(facts["goals"][:180])

    # 3. What they actually read — top two categories, not all five, because
    #    the tail of a decayed vector is noise.
    for category in list(facts["interests"])[:2]:
        by_source["category"].append(category)

    # Interleave, then truncate. Appending source by source and cutting at
    # MAX_QUERIES meant the last source added was the first one dropped, and
    # that source was `category` — the behavioural signal, which the ablation
    # shows is the most valuable input the ranker has. Someone with a resume,
    # a role and stated goals could therefore have their actual browsing
    # excluded from retrieval entirely. Round-robin gives every source that
    # produced a query at least one slot before any source gets a second.
    ordered: list[dict] = []
    for round_index in range(max(len(v) for v in by_source.values()) or 0):
        for source, texts in by_source.items():
            if round_index < len(texts):
                ordered.append({"text": texts[round_index], "source": source,
                                "trust": TRUST[source]})

    # Dedupe, keeping order, and drop anything too short to retrieve on.
    seen, unique = set(), []
    for q in ordered:
        key = q["text"].lower().strip()
        if len(key) > 3 and key not in seen:
            seen.add(key)
            unique.append(q)
    return unique[:MAX_QUERIES], facts


def fuse(result_lists: list[tuple[list, float]], k: int = RRF_K) -> dict[int, float]:
    """Trust-weighted Reciprocal Rank Fusion over per-query result lists.

    `result_lists` is [(products, trust)]. Standard RRF is the special case
    where every trust is 1.0, which is what `evals/sweep.py` compares against.

    Rank fusion rather than score fusion, still: the underlying hybrid
    retriever returns an order, not a calibrated score, so there is no
    magnitude here to sum even if we wanted to (Learning.md §2C). What changed
    is only that the ranks are now discounted at a rate the catalog's size
    justifies, and weighted by how much the query that produced them was
    worth.
    """
    fused: dict[int, float] = {}
    for products, trust in result_lists:
        for rank, product in enumerate(products, start=1):
            fused[product.id] = fused.get(product.id, 0.0) + trust / (k + rank)
    return fused


async def run(user_id: int) -> tuple[list[Product], dict]:
    """Retrieve candidates for one user. Returns (products, facts).

    Falls back to the catalog when a profile is too thin to generate a single
    query — a brand-new account with no resume, no role and no browsing. That
    is the cold-start case (§5.2), and the caller marks the result so the
    narrative never claims a targeted match it cannot justify.
    """
    from app.chat.retrieval import fallback_catalog, retrieve

    queries, facts = await build_queries(user_id)
    facts["queries"] = [q["text"] for q in queries]
    facts["query_sources"] = [q["source"] for q in queries]

    if not queries:
        facts["cold_start"] = True
        return await fallback_catalog(top_k=8), facts

    # Fused across QUERIES here, where chat/retrieval fuses across RETRIEVERS —
    # the same operator applied at a different level. Reusing chat retrieval
    # means the reranker, the budget filter and the degradation path are all
    # shared.
    by_id: dict[int, Product] = {}
    paths: list[str] = []
    lists: list[tuple[list, float]] = []

    for query in queries:
        products, path = await retrieve(query["text"], top_k=PER_QUERY,
                                        max_price=facts.get("budget_max"),
                                        rerank_mode="fusion")
        paths.append(path)
        for product in products:
            by_id[product.id] = product
        lists.append((products, query["trust"]))

    ranked = fuse(lists)
    facts["retrieval_paths"] = paths
    facts["rrf"] = ranked
    if not ranked:
        facts["cold_start"] = True
        return await fallback_catalog(top_k=8), facts

    ordered = sorted(ranked, key=lambda pid: -ranked[pid])
    return [by_id[pid] for pid in ordered], facts
