"""Golden-set retrieval evaluation: `python -m evals.golden`.

Hand-labelled queries with graded relevance (0-3) against the synthetic
catalog (and a small set against the original 12 courses). Five retrieval
systems are scored side by side, so the contribution of each stage — full
text, vectors, fusion, re-ranking — is measured rather than asserted.
"""
