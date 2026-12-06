"""Seed a persona into the database, then run it through the real pipeline.

Nothing here reimplements the system under test. The interest vector comes
from `interests.refresh_interests`, the queries from `retrieve.build_queries`,
the ranking from `fusion_rank.run` — an evaluation that scores a
reimplementation measures the reimplementation, and would keep reporting good
numbers after production broke.

The one thing that *is* substituted is the retriever, behind `mode`:

  lexical   deterministic term-overlap scoring, defined below. No embeddings,
            no Chroma, no API key, no network — so the suite runs in CI, on a
            laptop with no credentials, and identically on every machine.
  semantic  the real hybrid path (`app.rag.retrieve`), which needs
            an embedded Chroma collection.

Both are reported with the mode stamped on every row, because a lexical
number presented as a semantic one is the specific dishonesty this file has
to avoid. `lexical` is a real measurement of the *ranker*; it is not a
measurement of retrieval quality, and the report says so.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select

from app.db.models import Event, Product, Recommendation, ResumeAnalysis, User, UserProfile
from app.db.session import async_session

# The damping constant and the fusion itself now live in production
# (`app.agent.nodes.retrieve.RRF_K` / `fuse`) and are imported at the call
# site, so there is nothing to keep in sync here. The earlier copy of the
# constant is gone deliberately: the test that guarded it was the thing that
# caught this refactor, which is the argument for never having duplicated it.

_WORD = re.compile(r"[a-z0-9]+")


def _terms(text: str) -> set[str]:
    return set(_WORD.findall((text or "").lower()))


def _product_text(p: Product) -> str:
    tags = " ".join(p.tags or []) if isinstance(p.tags, list) else ""
    return f"{p.title} {p.category} {tags} {(p.description or '')[:600]}"


def retrieve_lexical(query: str, products: list[Product], top_k: int,
                     max_price: float | None = None) -> list[Product]:
    """Deterministic first-stage retrieval: IDF-ish weighted term overlap.

    Rare terms count for more than common ones, so "langgraph" outweighs
    "course" — without which every query retrieves whatever course has the
    longest description. This is the same shape as the real retriever (a
    ranked list per query, fused by RRF upstream), not a stand-in for its
    semantic recall.
    """
    pool = [p for p in products
            if max_price is None or (p.price or 0.0) <= max_price]
    if not pool:
        return []

    document_terms = {p.id: _terms(_product_text(p)) for p in pool}
    # Document frequency over the *filtered* pool, so a budget filter does not
    # leave the weighting describing courses that can no longer be returned.
    frequency: dict[str, int] = {}
    for terms in document_terms.values():
        for term in terms:
            frequency[term] = frequency.get(term, 0) + 1

    query_terms = _terms(query)
    if not query_terms:
        return []

    scored = []
    for p in pool:
        overlap = query_terms & document_terms[p.id]
        if not overlap:
            continue
        score = sum(1.0 / frequency[term] for term in overlap)
        # Title hits are the strongest lexical signal a catalog offers.
        score += 0.5 * len(query_terms & _terms(p.title))
        scored.append((score, p.slug, p))

    scored.sort(key=lambda row: (-row[0], row[1]))
    return [p for _, _, p in scored[:top_k]]


async def seed_catalog(dirpath: str = "data/data_1") -> int:
    """Load the real curated catalog into `products`. Idempotent."""
    from app.rag.ingest import ingest

    async with async_session() as s:
        await ingest(s, dirpath)
        await s.commit()
    async with async_session() as s:
        rows = (await s.execute(
            select(Product).where(Product.is_active.is_(True))
        )).scalars().all()
        return len(rows)


async def active_products() -> list[Product]:
    async with async_session() as s:
        return list((await s.execute(
            select(Product).where(Product.is_active.is_(True))
            .order_by(Product.slug)
        )).scalars().all())


async def seed_persona(persona) -> int:
    """Create the user, profile, ATS row and backdated events. Returns user_id.

    A fresh user per call, with a unique email, so replaying the same persona
    under five systems compares five identical starting states rather than one
    state that five systems have each already modified.
    """
    now = datetime.utcnow()
    async with async_session() as s:
        user = User(email=f"eval-{persona.key}-{uuid.uuid4().hex[:8]}@example.com",
                    password_hash="x", is_active=True)
        s.add(user)
        await s.flush()

        s.add(UserProfile(
            user_id=user.id,
            target_role=persona.target_role,
            goals=persona.goals,
            experience_years=persona.experience_years,
            budget_max=persona.budget_max,
            skills=list(persona.skills),
        ))

        # No resume means no gap evidence. The absence has to be real, so
        # `gap_match` is exercised at 0.0 rather than at some default.
        if persona.missing_skills:
            s.add(ResumeAnalysis(
                user_id=user.id,
                target_role=persona.target_role or "AI Engineer",
                ats_score=persona.ats_score or 60,
                missing_skills=list(persona.missing_skills),
                is_current=True,
            ))

        slugs = {e["slug"] for e in persona.events if e["slug"]}
        by_slug = {}
        if slugs:
            by_slug = {p.slug: p.id for p in (await s.execute(
                select(Product).where(Product.slug.in_(slugs))
            )).scalars().all()}

        for event in persona.events:
            product_id = by_slug.get(event["slug"]) if event["slug"] else None
            s.add(Event(
                event_uuid=uuid.uuid4().hex,
                user_id=user.id,
                session_id=f"eval-{persona.key}",
                event_type=event["type"],
                product_id=product_id,
                query=event["query"] or None,
                dwell_ms=event["dwell_ms"],
                meta=event["meta"],
                ts=now - timedelta(hours=event["hours_ago"]),
            ))

        await s.commit()
        return user.id


async def cleanup_user(user_id: int) -> None:
    """Remove one replayed user. Personas are replayed many times per run and
    an accumulating events table would make later systems score against
    earlier ones' leftovers."""
    async with async_session() as s:
        await s.execute(delete(Event).where(Event.user_id == user_id))
        await s.execute(delete(Recommendation).where(Recommendation.user_id == user_id))
        await s.execute(delete(ResumeAnalysis).where(ResumeAnalysis.user_id == user_id))
        await s.execute(delete(UserProfile).where(UserProfile.user_id == user_id))
        await s.execute(delete(User).where(User.id == user_id))
        await s.commit()


async def retrieve_candidates(user_id: int, products: list[Product],
                              mode: str = "lexical", *,
                              rrf_k: int | None = None,
                              use_trust: bool = True) -> tuple[list[Product], dict]:
    """Production query planning; swappable retrieval; production RRF fusion.

    `build_queries` is the real thing, so the multi-query design (one query
    per signal rather than one blended query) is genuinely under test — which
    is the point of the `two_interests` persona.
    """
    from app.agent.nodes.retrieve import PER_QUERY, RRF_K, build_queries, fuse

    queries, facts = await build_queries(user_id)
    facts["queries"] = [q["text"] for q in queries]
    facts["query_sources"] = [q["source"] for q in queries]
    facts["retrieval_mode"] = mode

    if not queries:
        facts["cold_start"] = True
        return products[:8], facts

    by_id: dict[int, Product] = {}
    lists: list[tuple[list, float]] = []

    for query in queries:
        if mode == "semantic":
            from app.rag import retrieve as hybrid

            hits, _path = await hybrid(query["text"], top_k=PER_QUERY,
                                       max_price=facts.get("budget_max"),
                                       rerank_mode="fusion")
        else:
            hits = retrieve_lexical(query["text"], products, PER_QUERY,
                                    max_price=facts.get("budget_max"))
        for product in hits:
            by_id[product.id] = product
        # use_trust=False reproduces textbook RRF, which is the baseline the
        # sweep has to beat before the weighting is allowed to stay.
        lists.append((hits, query["trust"] if use_trust else 1.0))

    ranked = fuse(lists, k=RRF_K if rrf_k is None else rrf_k)
    facts["rrf"] = ranked
    if not ranked:
        facts["cold_start"] = True
        # Even the fallback honours a stated budget — an empty retrieval must
        # not become the one path where an over-budget course reaches a card.
        budget = facts.get("budget_max")
        pool = [p for p in products
                if budget is None or (p.price or 0.0) <= budget]
        return pool[:8], facts

    ordered = sorted(ranked, key=lambda pid: -ranked[pid])
    return [by_id[pid] for pid in ordered], facts


async def run_persona(persona, system: str, *, top_k: int = 5,
                      mode: str = "lexical", seed: int = 1729,
                      rrf_k: int | None = None, use_trust: bool = True,
                      weights: dict[str, float] | None = None) -> dict:
    """Replay one persona through one system. Returns a metrics-ready row.

    `llm_calls` is 0 by construction: this harness stops at the ranked set and
    never invokes `generate`. That is deliberate — the persuasive copy is not
    what is being measured, and an evaluator that spends model calls cannot be
    run on every commit. The efficiency claim is measured separately, from the
    planner's own decisions.
    """
    from app.agent.interests import refresh_interests
    from app.agent.nodes import fusion_rank
    from app.agent.triggers import should_run
    from evals.baselines import popularity_counts, rank_popularity, rank_random, weights_for
    from evals.personas import PERSONAS

    products = await active_products()
    user_id = await seed_persona(persona)
    try:
        interest_report = await refresh_interests(user_id)
        will_run, reason, diagnostics = await should_run(user_id, "")

        candidates, facts = await retrieve_candidates(
            user_id, products, mode, rrf_k=rrf_k, use_trust=use_trust)

        if system == "random":
            ranked_products = rank_random(candidates, top_k, seed)
        elif system == "popularity":
            counts = popularity_counts(PERSONAS.values())
            ranked_products = rank_popularity(candidates, counts, top_k)
        else:
            rows = await fusion_rank.run(
                user_id, candidates, facts, top_k=top_k,
                weights=weights if weights is not None else weights_for(system))
            ranked_products = [row["product"] for row in rows]

        return {
            "persona": persona.key,
            "system": system,
            "mode": mode,
            "slugs": [p.slug for p in ranked_products],
            "categories": [p.category for p in ranked_products],
            "prices": [float(p.price or 0.0) for p in ranked_products],
            "queries": facts.get("queries", []),
            "candidates": len(candidates),
            "llm_calls": 0,
            "would_trigger": will_run,
            "trigger_reason": reason,
            "trigger_diagnostics": diagnostics,
            "top_interest": interest_report.get("top", ""),
            "interests": interest_report.get("interests", {}),
        }
    finally:
        # Always, including on assertion failure inside a test — a leaked
        # eval user pollutes every subsequent persona's popularity baseline.
        await cleanup_user(user_id)
