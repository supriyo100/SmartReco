"""Retrieval and diversity metrics. Pure functions — no DB, no app imports.

Kept import-free of `app.*` on purpose: these are the instruments, and an
instrument that depends on the thing it measures cannot be trusted to fail
independently of it. Every function here is verifiable by hand against a
worked example, and `tests/test_evals.py` does exactly that — a silent bug in
`ndcg_at_k` would invalidate every number this project ever publishes, which
is the single worst failure mode an evaluation harness has.

Relevance and diversity are reported together, always (Learning.md §7.1). A
list of five near-identical relevant items scores perfectly on nDCG and is a
worse answer than a mixed set; five random items are maximally diverse and
useless. Neither family is valid alone.
"""
from __future__ import annotations

import math
from collections.abc import Hashable, Iterable, Sequence

# Graded relevance, declared per persona in advance (never inferred from what
# the system returned — that would make every metric circular).
GAIN_PRIMARY = 2.0      # squarely what this persona is looking for
GAIN_SECONDARY = 1.0    # defensible, adjacent, would not be a mistake to show


def precision_at_k(ranked: Sequence[Hashable],
                   relevant: Iterable[Hashable], k: int) -> float:
    """Fraction of the top-k that is relevant."""
    if k <= 0:
        return 0.0
    relevant = set(relevant)
    top = list(ranked)[:k]
    if not top:
        return 0.0
    return sum(1 for x in top if x in relevant) / float(k)


def recall_at_k(ranked: Sequence[Hashable],
                relevant: Iterable[Hashable], k: int) -> float:
    """Fraction of all relevant items that made the top-k.

    With a 12-course catalog and k=5, recall is bounded by k/|relevant| and
    will read low whenever a persona has many relevant courses. That is a
    property of the denominator, not a failure — reported because a ranking
    change that quietly drops coverage of the relevant set should be visible.
    """
    relevant = set(relevant)
    if not relevant:
        return 0.0
    return sum(1 for x in list(ranked)[:k] if x in relevant) / float(len(relevant))


def _dcg(gains: Sequence[float]) -> float:
    """Discounted cumulative gain. Position i (0-based) is discounted by
    log2(i + 2), so rank 1 is undiscounted and rank 2 is divided by log2(3)."""
    return sum(g / math.log2(i + 2) for i, g in enumerate(gains))


def ndcg_at_k(ranked: Sequence[Hashable],
              gains_by_id: dict[Hashable, float], k: int) -> float:
    """Normalized DCG against the best achievable ordering of the same gains.

    The ideal list is built from the declared gains, not from the candidate
    pool, so a system cannot score 1.0 by being handed a bad pool.
    """
    gains = [gains_by_id.get(x, 0.0) for x in list(ranked)[:k]]
    ideal = sorted(gains_by_id.values(), reverse=True)[:k]
    denominator = _dcg(ideal)
    if denominator <= 0.0:
        return 0.0
    return _dcg(gains) / denominator


def mrr(ranked: Sequence[Hashable], relevant: Iterable[Hashable]) -> float:
    """Reciprocal rank of the first relevant hit. 0.0 if there is none.

    Answers "how far does someone have to read before the list earns its
    keep", which precision@k averages away.
    """
    relevant = set(relevant)
    for position, item in enumerate(ranked, start=1):
        if item in relevant:
            return 1.0 / position
    return 0.0


def diversity_at_k(categories: Sequence[str], k: int) -> float:
    """Distinct categories in the top-k, over the number of slots actually
    filled. 1.0 means every card came from a different category.

    Divided by the filled count rather than by k so a short set is not
    penalised twice — once for being short, once for looking undiverse.
    """
    top = [c for c in list(categories)[:k]]
    if not top:
        return 0.0
    return len(set(top)) / float(len(top))


def intra_list_similarity(items: Sequence[Hashable],
                          similarity) -> float:
    """Mean pairwise similarity within the returned set. Lower is more diverse.

    Complements `diversity_at_k`, which can only see a coarse categorical
    label: two courses in different categories can still be near-duplicates in
    substance, and that is exactly the failure a category cap cannot detect
    (Learning.md §6.3).
    """
    items = list(items)
    if len(items) < 2:
        return 0.0
    pairs = [(a, b) for i, a in enumerate(items) for b in items[i + 1:]]
    return sum(similarity(a, b) for a, b in pairs) / float(len(pairs))


def coverage(all_sets: Iterable[Sequence[Hashable]],
             catalog: Iterable[Hashable]) -> float:
    """Fraction of the catalog that appeared in *any* set, across all personas.

    A systemic metric, not a per-query one: it answers "are we always showing
    the same three popular courses", which no single-list metric can see. The
    cheapest honest diversity signal available without labelled subtopics.
    """
    catalog = set(catalog)
    if not catalog:
        return 0.0
    shown = {item for one_set in all_sets for item in one_set}
    return len(shown & catalog) / float(len(catalog))


def jaccard(a: Iterable[Hashable], b: Iterable[Hashable]) -> float:
    """Set overlap — the similarity function `intra_list_similarity` is given
    when comparing courses by their tag/category vocabulary."""
    a, b = set(a), set(b)
    if not a and not b:
        return 0.0
    union = a | b
    return len(a & b) / float(len(union)) if union else 0.0


def summarize(ranked_slugs: Sequence[str], categories: Sequence[str],
              gains_by_slug: dict[str, float], k: int) -> dict:
    """Every metric for one persona × one system, in one row.

    Relevance and diversity in the same dict by construction, so no caller can
    report one without the other.
    """
    relevant = {slug for slug, gain in gains_by_slug.items() if gain > 0}
    return {
        "precision": round(precision_at_k(ranked_slugs, relevant, k), 4),
        "recall": round(recall_at_k(ranked_slugs, relevant, k), 4),
        "ndcg": round(ndcg_at_k(ranked_slugs, gains_by_slug, k), 4),
        "mrr": round(mrr(ranked_slugs, relevant), 4),
        "diversity": round(diversity_at_k(categories, k), 4),
        "returned": len(list(ranked_slugs)[:k]),
    }
