"""Tests for the evaluation harness itself.

An evaluator is the one component whose bugs are invisible: a wrong nDCG does
not crash, it prints a plausible number that then goes into a README and a
conference talk. So every metric here is checked against a value computed by
hand in the test body, not against whatever the implementation happens to
return.

Three groups:
  * metrics      — arithmetic, verified against worked examples
  * personas     — labels are declared before the run and point at real courses
  * harness      — the replay path measures production, not a copy of it
"""
from __future__ import annotations

import math

import pytest

from evals import metrics
from evals.baselines import (
    ABLATIONS,
    RRF_ONLY,
    SYSTEMS,
    ablation_weights,
    popularity_counts,
    rank_popularity,
    rank_random,
    weights_for,
)
from evals.personas import ALL_SLUGS, PERSONAS, RANKING_PERSONAS

# --- metrics: precision / recall --------------------------------------------


def test_precision_counts_hits_in_the_top_k():
    ranked = ["a", "b", "c", "d", "e"]
    assert metrics.precision_at_k(ranked, {"a", "c"}, 5) == pytest.approx(0.4)


def test_precision_divides_by_k_not_by_what_was_returned():
    """A judgement call, pinned deliberately: a system that returns one course
    and gets it right has not achieved P@5 = 1.0. Dividing by the returned
    length would let an under-full set score perfectly."""
    assert metrics.precision_at_k(["a"], {"a"}, 5) == pytest.approx(0.2)


def test_precision_ignores_relevant_items_below_the_cut():
    assert metrics.precision_at_k(["x", "y", "a"], {"a"}, 2) == 0.0


def test_recall_is_over_the_whole_relevant_set():
    assert metrics.recall_at_k(["a", "b"], {"a", "b", "c", "d"}, 5) == pytest.approx(0.5)


def test_recall_of_an_empty_label_set_is_zero_not_one():
    """No labels means nothing was asked for. Returning 1.0 would make an
    unlabelled persona look like a perfect score."""
    assert metrics.recall_at_k(["a"], set(), 5) == 0.0


# --- metrics: nDCG ----------------------------------------------------------


def test_ndcg_matches_a_hand_computed_value():
    """ranked = [a, b, c] with gains a=1, c=1.

        DCG  = 1/log2(2) + 0/log2(3) + 1/log2(4) = 1 + 0 + 0.5   = 1.5
        IDCG = 1/log2(2) + 1/log2(3)             = 1 + 0.63093   = 1.63093
        nDCG = 1.5 / 1.63093                                     = 0.91972
    """
    expected = 1.5 / (1.0 + 1.0 / math.log2(3))
    got = metrics.ndcg_at_k(["a", "b", "c"], {"a": 1.0, "c": 1.0}, 3)
    assert got == pytest.approx(expected, abs=1e-4)
    assert got == pytest.approx(0.9197, abs=1e-4)


def test_ndcg_is_one_for_the_ideal_ordering():
    gains = {"a": 2.0, "b": 1.0}
    assert metrics.ndcg_at_k(["a", "b"], gains, 2) == pytest.approx(1.0)


def test_ndcg_rewards_the_better_ordering_of_the_same_items():
    """The property that separates nDCG from precision: order matters."""
    gains = {"a": 2.0, "b": 1.0}
    good = metrics.ndcg_at_k(["a", "b"], gains, 2)
    bad = metrics.ndcg_at_k(["b", "a"], gains, 2)
    assert good > bad


def test_ndcg_is_zero_when_nothing_relevant_was_declared():
    assert metrics.ndcg_at_k(["a", "b"], {}, 5) == 0.0


def test_ndcg_ideal_comes_from_the_labels_not_the_returned_pool():
    """A system handed a pool containing only one relevant course must not
    score 1.0 just because it ranked that one first."""
    gains = {"a": 2.0, "b": 2.0, "c": 2.0}
    assert metrics.ndcg_at_k(["a"], gains, 3) < 0.5


# --- metrics: MRR, diversity, coverage --------------------------------------


def test_mrr_is_the_reciprocal_of_the_first_hit():
    assert metrics.mrr(["x", "y", "z"], {"z"}) == pytest.approx(1 / 3)
    assert metrics.mrr(["z", "y"], {"z"}) == pytest.approx(1.0)
    assert metrics.mrr(["x"], {"z"}) == 0.0


def test_diversity_counts_distinct_categories():
    assert metrics.diversity_at_k(["A", "A", "B"], 3) == pytest.approx(2 / 3)
    assert metrics.diversity_at_k(["A", "B", "C"], 3) == pytest.approx(1.0)
    assert metrics.diversity_at_k(["A", "A", "A"], 3) == pytest.approx(1 / 3)


def test_diversity_does_not_punish_a_short_set_twice():
    """Two cards from two categories is fully diverse for its length. Dividing
    by k would report 0.4 and confuse 'short' with 'repetitive'."""
    assert metrics.diversity_at_k(["A", "B"], 5) == pytest.approx(1.0)


def test_coverage_is_over_the_whole_catalog():
    shown = [["a", "b"], ["b", "c"]]
    assert metrics.coverage(shown, ["a", "b", "c", "d"]) == pytest.approx(0.75)


def test_coverage_ignores_items_outside_the_catalog():
    assert metrics.coverage([["a", "zzz"]], ["a", "b"]) == pytest.approx(0.5)


def test_intra_list_similarity_falls_when_items_differ():
    same = metrics.intra_list_similarity(
        [("rag", "llm"), ("rag", "llm")], lambda a, b: metrics.jaccard(a, b))
    different = metrics.intra_list_similarity(
        [("rag", "llm"), ("mlops", "docker")], lambda a, b: metrics.jaccard(a, b))
    assert same == pytest.approx(1.0)
    assert different < same


def test_intra_list_similarity_of_a_single_item_is_zero():
    assert metrics.intra_list_similarity([("x",)], metrics.jaccard) == 0.0


def test_summarize_always_reports_relevance_and_diversity_together():
    """Learning.md §7.1: a diversity number alone is trivially gameable and a
    relevance number alone hides redundancy. The shape enforces the rule."""
    row = metrics.summarize(["a", "b"], ["A", "B"], {"a": 2.0}, 5)
    assert {"precision", "recall", "ndcg", "mrr", "diversity"} <= set(row)


# --- personas: labels are real and declared in advance ----------------------


def test_every_persona_event_points_at_a_real_course():
    """A renamed slug must fail the suite rather than silently score zero."""
    for persona in PERSONAS.values():
        for event in persona.events:
            if event["slug"]:
                assert event["slug"] in ALL_SLUGS, (
                    f"{persona.key} browses unknown course {event['slug']!r}")


def test_every_relevance_label_points_at_a_real_course():
    for persona in PERSONAS.values():
        for slug in persona.relevant:
            assert slug in ALL_SLUGS, (
                f"{persona.key} labels unknown course {slug!r} as relevant")


def test_catalog_shorthand_matches_the_files_on_disk():
    """ALL_SLUGS is hand-written; the catalog is the source of truth. This is
    the test that catches a typo in either one."""
    from app.catalog.loader import load_all

    on_disk = {course["slug"] for course in load_all("data/data_1")}
    assert set(ALL_SLUGS) == on_disk


def test_gains_are_positive_and_graded():
    for persona in PERSONAS.values():
        for slug, gain in persona.relevant.items():
            assert gain > 0, f"{persona.key}: {slug} labelled with gain {gain}"


def test_the_planner_persona_carries_no_ranking_labels():
    """no_intent_browser tests whether a run happens at all. Giving it
    relevance labels would quietly turn it into a ranking test it must fail."""
    assert PERSONAS["no_intent_browser"].relevant == {}
    assert PERSONAS["no_intent_browser"].expect["must_not_trigger"] is True


def test_ranking_personas_exclude_the_planner_persona():
    """Its zeroes must not be averaged into the ranking aggregates."""
    keys = {p.key for p in RANKING_PERSONAS}
    assert "no_intent_browser" not in keys
    assert len(keys) == 6


def test_two_interests_demands_both_of_its_categories():
    """The assertion that a blended-query design fails by construction."""
    expected = PERSONAS["two_interests"].expect["must_include_categories"]
    assert len(expected) == 2


def test_budget_personas_declare_a_price_ceiling():
    for key in ("budget_beginner", "price_sensitive"):
        persona = PERSONAS[key]
        assert persona.budget_max is not None
        assert persona.expect["max_price"] == persona.budget_max


# --- harness invariants -----------------------------------------------------


def test_the_eval_fuses_with_production_code_not_a_copy():
    """The eval must call production's `fuse`, or the two can disagree about
    what retrieval returned while both look correct."""
    import inspect

    from evals import replay

    source = inspect.getsource(replay.retrieve_candidates)
    assert "from app.agent.nodes.retrieve import" in source
    assert "fuse(" in source
    assert not hasattr(replay, "RRF_K"), (
        "replay must not keep its own damping constant — import production's")


def test_rrf_damping_suits_the_catalog_not_the_literature():
    """k=60 is the web-scale default and is nearly flat over an 8-deep list.

    The constant is only defensible if rank 1 actually outscores rank 8 by
    enough to survive fusion across five queries, so pin the mechanism rather
    than the number: a future k change has to keep the discount real.
    """
    from app.agent.nodes.retrieve import PER_QUERY, RRF_K

    best, worst = 1.0 / (RRF_K + 1), 1.0 / (RRF_K + PER_QUERY)
    spread = (best - worst) / best
    assert spread > 0.25, (
        f"k={RRF_K} discounts rank 1 vs rank {PER_QUERY} by only {spread:.1%} — "
        "the fusion is counting how many queries returned a course, not how "
        "well it ranked")


def test_query_trust_is_uniform_until_a_sweep_says_otherwise():
    """Weighting queries by source trust measured worse (evals/sweep.py) and
    was reverted. This pins the revert so it is not silently re-proposed."""
    from app.agent.nodes.retrieve import TRUST

    assert set(TRUST.values()) == {1.0}


def test_fuse_is_plain_rrf_when_trust_is_uniform():
    from app.agent.nodes.retrieve import fuse

    a, b = _Stub(1), _Stub(2)
    fused = fuse([([a, b], 1.0)], k=10)
    assert fused[a.id] == pytest.approx(1 / 11)
    assert fused[b.id] == pytest.approx(1 / 12)


def test_fuse_accumulates_across_queries():
    """A course two queries agree on must outrank one only a single query
    found at the same depth — that is the whole point of fusing."""
    from app.agent.nodes.retrieve import fuse

    a, b = _Stub(1), _Stub(2)
    fused = fuse([([a], 1.0), ([a], 1.0), ([b], 1.0)], k=10)
    assert fused[a.id] > fused[b.id]


def test_retrieval_weight_no_longer_dominates_the_ranker():
    """Retrieval builds the candidate pool; it must not also own the ordering.
    Learning.md §2D — recall stage and precision stage are different jobs."""
    from app.agent.nodes.fusion_rank import WEIGHTS

    assert WEIGHTS["rrf"] < WEIGHTS["interest_match"], (
        "rrf outweighs the behavioural signal — retrieval is being counted "
        "twice, once as the pool and once as the ranking")
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9


def test_ablation_weights_drop_the_term_and_renormalise():
    weights = ablation_weights("gap_match")
    assert "gap_match" not in weights
    assert sum(weights.values()) == pytest.approx(1.0)


def test_every_weight_has_an_ablation():
    from app.agent.nodes.fusion_rank import WEIGHTS

    assert {a[1:] for a in ABLATIONS} == set(WEIGHTS)


def test_smartreco_uses_production_weights_unmodified():
    """`weights_for('smartreco')` must be None so the run reads WEIGHTS itself.
    A copied dict here would keep scoring the old values after a reweight."""
    assert weights_for("smartreco") is None


def test_named_baselines_isolate_one_signal_each():
    assert weights_for("rrf_only") == RRF_ONLY
    assert set(weights_for("interest_only")) == {"interest_match"}


def test_random_baseline_is_reproducible_for_a_seed():
    pool = [_Stub(i) for i in range(10)]
    first = [p.slug for p in rank_random(pool, 5, seed=7)]
    second = [p.slug for p in rank_random(pool, 5, seed=7)]
    assert first == second
    assert [p.slug for p in rank_random(pool, 5, seed=8)] != first


def test_popularity_is_a_total_order():
    """Ties broken to the slug, so the baseline cannot wobble between runs."""
    pool = [_Stub(1, rating=4.0), _Stub(2, rating=4.0)]
    counts = popularity_counts([])
    assert [p.slug for p in rank_popularity(pool, counts, 2)] == ["s1", "s2"]


def test_popularity_counts_are_global_not_per_user():
    counts = popularity_counts(PERSONAS.values())
    # The catalog's most-browsed course across every persona, which is exactly
    # what a naive recommender would show to all of them.
    assert sum(counts.values()) > 0
    assert max(counts.values()) >= 2


class _Stub:
    def __init__(self, i, rating=4.5):
        self.id, self.slug, self.rating = i, f"s{i}", rating
        self.price, self.category, self.title = 1000.0, "GenAI", f"C{i}"


# --- end to end: the replay path -------------------------------------------

_catalog_ready = False


async def _catalog():
    from evals.replay import seed_catalog

    global _catalog_ready
    if not _catalog_ready:
        assert await seed_catalog("data/data_1") > 0
        _catalog_ready = True


async def test_replay_returns_top_k_from_the_real_catalog(db):
    from evals.replay import run_persona

    await _catalog()
    result = await run_persona(PERSONAS["career_switcher"], "smartreco", top_k=5)
    assert 0 < len(result["slugs"]) <= 5
    assert set(result["slugs"]) <= set(ALL_SLUGS)
    assert result["llm_calls"] == 0


async def test_replay_leaves_no_user_behind(db):
    """Personas are replayed once per system; a leaked user would let one
    system's events contaminate the next system's popularity baseline."""
    from sqlalchemy import func, select

    from app.db.models import User
    from app.db.session import async_session
    from evals.replay import run_persona

    await _catalog()
    async with async_session() as s:
        before = (await s.execute(select(func.count(User.id)))).scalar()
    await run_persona(PERSONAS["confused"], "smartreco")
    async with async_session() as s:
        after = (await s.execute(select(func.count(User.id)))).scalar()
    assert before == after


async def test_the_planner_declines_the_no_intent_browser(db):
    """The cost assertion. Generating here spends a model call to produce a
    popularity list — the failure this project exists to avoid."""
    from evals.replay import run_persona

    await _catalog()
    result = await run_persona(PERSONAS["no_intent_browser"], "smartreco")
    assert result["would_trigger"] is False
    assert result["trigger_reason"] == "cold_start_floor"


async def test_a_stated_budget_is_never_exceeded(db):
    """Budget is a SQL filter, not a polite request in a prompt. One
    over-budget card is a correctness bug, not a ranking miss."""
    from evals.replay import run_persona

    await _catalog()
    persona = PERSONAS["budget_beginner"]
    result = await run_persona(persona, "smartreco")
    assert result["prices"], "no courses returned — cannot assert the filter"
    assert max(result["prices"]) <= persona.budget_max


async def test_both_interests_survive_into_the_set(db):
    """The multi-query + RRF design under test. A single blended query points
    at the midpoint of two interests and represents neither."""
    from evals.replay import run_persona

    await _catalog()
    persona = PERSONAS["two_interests"]
    result = await run_persona(persona, "smartreco")
    assert set(persona.expect["must_include_categories"]) <= set(result["categories"])


async def test_behaviour_beats_contradictory_search_text(db):
    """`confused` searches for three things and reads only one. interests.py
    deliberately does not mine categories from query text, so the vector must
    follow the dwell."""
    from evals.replay import run_persona

    await _catalog()
    persona = PERSONAS["confused"]
    result = await run_persona(persona, "smartreco")
    assert result["top_interest"] == persona.expect["top_interest_category"]


async def test_the_ranker_beats_a_random_floor(db):
    """The weakest possible claim, and the one that must never fail: if the
    six-term ranker cannot beat a seeded shuffle of the same candidates, the
    signal it claims to use is not in the data."""
    from evals import metrics as m
    from evals.replay import run_persona

    await _catalog()
    smart, chance = 0.0, 0.0
    for persona in RANKING_PERSONAS:
        for system, bucket in (("smartreco", "smart"), ("random", "random")):
            result = await run_persona(persona, system)
            score = m.ndcg_at_k(result["slugs"], persona.relevant, 5)
            if bucket == "smart":
                smart += score
            else:
                chance += score
    assert smart > chance, f"ranker {smart:.4f} did not beat random {chance:.4f}"


async def test_every_system_in_the_report_actually_runs(db):
    """A system named in SYSTEMS but broken would silently vanish from the
    table rather than failing the run."""
    from evals.replay import run_persona

    await _catalog()
    for system in SYSTEMS:
        result = await run_persona(PERSONAS["advanced_practitioner"], system)
        assert result["system"] == system
        assert isinstance(result["slugs"], list)
