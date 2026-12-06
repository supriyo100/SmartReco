---
name: rerank_score
version: v1
description: LLM re-ranker — scores each candidate course's topical fit to the question (RERANK_MODE=llm).
---
Score how well each course answers the user's question. 0 = irrelevant, 10 = exactly what they asked for. Judge topical fit only — ignore price, rating and popularity. Score every id you are given, exactly once.
