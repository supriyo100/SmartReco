"""The systems being compared, and the ablation.

A number with no baseline is not evidence. "nDCG@5 = 0.83" means nothing until
it sits next to what a naive system scores on the same catalog, the same
personas and the same labels — so every run reports five systems, and the
comparison that matters is not against random but against `rrf_only`.

  random        seeded shuffle. The floor. If a system cannot beat this, the
                signal it claims to use is not in the data.
  popularity    most-viewed courses across every persona, ignoring who is
                asking. What a recommender degenerates into when behaviour is
                collected but not used.
  rrf_only      retrieval order, unranked. This is "just semantic search" —
                the honest question the whole ranker has to answer. The README
                claim that SmartReco is more than retrieval with a caption is
                exactly the gap between this row and the last one.
  interest_only the behavioural vector alone, with retrieval order discarded.
                The mirror of the above: behaviour without relevance.
  smartreco     the real six-term ranker, unchanged.

The ablation removes one term at a time and renormalises the rest, which is
how a weight stops being an assertion. The README currently claims gap_match
"earns its 0.22" — this is the run that either supports that sentence or
retires it.
"""
from __future__ import annotations

import random as _random
from collections import Counter

from app.agent.nodes.fusion_rank import WEIGHTS

# Ranking is done by `fusion_rank.run` for every weight-based system, so a
# baseline and the production ranker differ only in their weight vector —
# never in their exclusion rules, their category cap or their repeat penalty.
# Anything else would compare two implementations rather than two policies.

RRF_ONLY = {"rrf": 1.0}
INTEREST_ONLY = {"interest_match": 1.0}


def ablation_weights(dropped: str) -> dict[str, float]:
    """WEIGHTS with one term zeroed and the remainder renormalised to 1.0.

    Renormalised, not merely zeroed: leaving the others summing to 0.78 would
    shrink every score uniformly and change nothing about the *order*, which
    would make every ablation look like a no-op. The question being asked is
    "what happens when this term's influence is redistributed to the others",
    not "what happens when all scores get smaller".
    """
    remaining = {k: v for k, v in WEIGHTS.items() if k != dropped}
    total = sum(remaining.values()) or 1.0
    return {k: v / total for k, v in remaining.items()}


ABLATIONS = [f"-{term}" for term in WEIGHTS]


def weights_for(system: str) -> dict[str, float] | None:
    """The weight vector for a named system, or None if it is not weight-based
    (random and popularity do their own ordering)."""
    if system == "smartreco":
        return None            # None means "use production WEIGHTS"
    if system == "rrf_only":
        return RRF_ONLY
    if system == "interest_only":
        return INTEREST_ONLY
    if system.startswith("-"):
        return ablation_weights(system[1:])
    return None


def rank_random(candidates, top_k: int, seed: int) -> list:
    """Seeded so a run is reproducible. An unseeded floor moves between runs
    and turns every small delta into an argument about noise."""
    pool = list(candidates)
    _random.Random(seed).shuffle(pool)
    return pool[:top_k]


def popularity_counts(personas) -> Counter:
    """Global product view counts across every persona.

    Deliberately not per-user: that is the point of the baseline. Popularity
    answers "what is everyone looking at", and a system that scores well here
    while scoring badly against the labels is telling you the catalog has a
    few obvious courses, not that it understands anyone.
    """
    counts: Counter = Counter()
    for persona in personas:
        for event in persona.events:
            if event["slug"]:
                counts[event["slug"]] += 1
    return counts


def rank_popularity(candidates, counts: Counter, top_k: int) -> list:
    """Most-viewed first, ties broken by catalog rating then slug.

    Slug is the final tiebreak so the ordering is total and the baseline does
    not wobble between runs on dict iteration order.
    """
    return sorted(
        candidates,
        key=lambda p: (-counts.get(p.slug, 0), -(p.rating or 0.0), p.slug),
    )[:top_k]


# Reported in this order. `smartreco` last so the table reads as a progression
# from "no signal" to "all of it".
SYSTEMS = ["random", "popularity", "rrf_only", "interest_only", "smartreco"]
