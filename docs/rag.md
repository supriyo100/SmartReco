# RAG: hybrid retrieval and a cross-encoder

![rag pipeline](assets/rag-pipeline.svg)

## Ingest — `app/rag/ingest.py`

- Ingest is idempotent: rows are keyed on `slug`, with a content hash per product, so an
  unchanged course is skipped.
- Each course is split into chunks (overview, objectives, module groups). The chunks are
  embedded with **`BAAI/bge-small-en-v1.5`** (384 dimensions, ONNX through fastembed, CPU).
  A process-level memo (capped at 20k entries) means re-ingesting costs a dict lookup.
- The product row, its generated `search_tsv` and its `chunks` are written in **one
  transaction**. There is no second store, so there is no outbox and nothing to reconcile.
- `make seed` loads `data/synthetic` (162 courses). `CATALOG=original make seed` loads the 12
  original courses. Admin edits re-index through `reindex_product` inside the request's own
  transaction.

## Search — `app/rag/search.py`

```
lexical  products.search_tsv @@ to_tsquery(OR of tokens)  ORDER BY ts_rank_cd   LIMIT 30
vector   min(chunk.embedding <=> embed(q)) per product                          LIMIT 30
fuse     RRF: score(d) = Σ 1 / (60 + rank_i(d))                     → top 20 (RERANK_POOL)
filter   is_active, max_price
rerank   RERANK_MODE                                                → top k
```

- **Why two retrievers.** Full text handles exact names ("Kubernetes", "dbt") that embeddings
  blur. Embeddings handle paraphrases ("stop my chatbot leaking data") that share no words
  with the course text.
- **Why RRF.** It fuses *ranks*, so a BM25-style score and a cosine distance never have to be
  calibrated against each other.
- **Lexical query safety.** User text is reduced to `\w+` tokens and joined with `|`, so input
  can never be read as tsquery operators.
- **Vector deduplication.** Each course is represented by its best chunk, so one long course
  cannot fill the candidate list.
- **The result reports itself.** `SearchResult(products, scores, mode_used, path,
  timings_ms)`. `path` is one of `hybrid | lexical | vector | none`.

## Re-rank — `app/rag/rerank.py`

| Mode | What | Cost | Use |
|---|---|---|---|
| `cross_encoder` | `Xenova/ms-marco-MiniLM-L-6-v2` via fastembed `TextCrossEncoder`, scoring (query, title + description + tags) pairs | ~0.5 s for 20 candidates on CPU | **default** |
| `heuristic` | weighted lexical pair features: overlap, title hit, tag hit, phrase, coverage | microseconds | fallback if the model can't load |
| `fusion` | RRF order unchanged | 0 | baseline |
| `llm` | one structured `complete()` call scoring each id 0–10. Invented ids are dropped. | one LLM call | needs a key; falls back to `cross_encoder` |

A small profile and level bonus is added as a tie-breaker. It is scaled so that it never
outweighs the query.

## Grounding

Every course a caller can name came from this function, which means it came from the
`products` table. The chat agent's `OutputGroundingMiddleware` strips course titles that were
not in a tool result. The recommendation pipeline's `validate` node rejects ids that were not
retrieved.

## Measurements

From `make eval` (44 queries, synthetic catalog; full table in
[evaluation.md](evaluation.md)):

| System | nDCG@5 | MRR | p50 |
|---|---|---|---|
| lexical | 0.686 | 0.808 | 2.7 ms |
| vector | **0.809** | **0.925** | 99 ms |
| hybrid+fusion | 0.755 | 0.856 | 60 ms |
| hybrid+heuristic | 0.736 | 0.837 | 62 ms |
| hybrid+cross_encoder | 0.790 | 0.899 | 622 ms |

**Reading the table:**

- The cross-encoder improves on fusion everywhere except level queries.
- Vector-only is best overall on this catalog, because the OR-tsquery adds noisy lexical
  candidates for sentence-like queries.
- Candidate fixes, none applied yet:
  - weighted RRF that favours the vector list
  - an AND-first tsquery that falls back to OR
  - a larger re-rank pool so the cross-encoder can recover more
