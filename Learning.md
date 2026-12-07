# Learning notes — retrieval techniques

Reference notes on the retrieval technique used by SmartReco's chat advisor
(`app/chat/retrieval.py`, `app/chat/rerank.py`), and a theoretical comparison
against the other retrieval architectures it could have used instead. Written
as a study doc, not a spec — the actual design rationale for *this* codebase
lives in `SmartReco_Architecture_v2_FINAL.md` §3 and §6.

---

## 1. What SmartReco actually does

Two stages, each solving a different problem.

### Stage 1 — Hybrid retrieval, fused by Reciprocal Rank Fusion

```
query ──┬──► dense: Chroma vector search (embeddings)  ──► ranked list A (top 24)
        └──► sparse: SQLite FTS5 (BM25-style ranking)   ──► ranked list B (top 24)
                              │
                    Reciprocal Rank Fusion (RRF, k=60)
                              │
                    one fused candidate pool (top 16)
```

- **Dense retriever**: the query is embedded (Mesh API, falling back to a local
  `nomic-embed-text-v1` model when Mesh is unavailable) and matched against
  Chroma by cosine/approximate-nearest-neighbor similarity. This is a
  **bi-encoder** design — query and documents are embedded independently and
  compared only by vector distance, never seen together by a model.
- **Sparse retriever**: SQLite's FTS5 extension, which ranks by `bm25()`
  internally. Query terms are individually quoted so free text can never be
  parsed as FTS5 operators, and OR-joined so a full sentence still matches
  partial overlaps.
- **Fusion — RRF, not score blending**: `score(doc) = Σ 1 / (k + rank_i(doc))`
  over every list the document appears in, `k = 60`. RRF combines *ranks*, not
  raw scores — which matters because a cosine similarity and a BM25 score are
  not on comparable scales, and inventing a blend weight between them would be
  a guess dressed up as a formula. RRF needs no calibration between retrievers
  at all.
- **Degradation is explicit, not silent**: if Chroma/Mesh is unavailable, the
  pool falls back to FTS5-only; the caller receives which path ran
  (`"hybrid"` / `"vector"` / `"fts"` / `"none"`) so a degraded answer is
  visible rather than indistinguishable from a good one.

### Stage 2 — Reranking (query, document) pairs

RRF's blind spot is structural: it fuses two *rankings* and never evaluates
the query against a document's actual content. So a second stage reorders the
fused pool by scoring `(query, course)` pairs jointly — the defining property
of a cross-encoder-*shaped* step, even where the scorer itself isn't a neural
network. Three interchangeable modes behind `RERANK_MODE`:

| Mode | What scores the pair | Cost |
|---|---|---|
| `fusion` | Nothing — RRF order kept as-is | zero |
| `cross_encoder` | Deterministic Python: weighted term overlap, title/tag hits, exact-phrase match, IDF-ish rarity weighting (`app/chat/rerank.py::pair_features`) | ~1 ms, no network |
| `llm` | One structured call scores every candidate 0–10 for topical fit | one extra LLM call/turn |

`cross_encoder` is named for the *shape* of the computation (query and
document scored together), not the implementation — there is no transformer
here, deliberately (§5). `llm` asks for **per-item scores**, not a reordered
list: a model asked to emit a permutation tends to drop or duplicate ids,
while independent scores are safe to sort in Python and any id the model
invents or repeats is dropped rather than trusted — the same grounding rule
applied everywhere else in this codebase.

### The constraint neither stage is allowed to violate

Retrieval doesn't just rank candidates — it defines the **only courses the
chat model is permitted to mention.** The generation step is checked
afterwards against this set; anything else is grounding failure, not a
ranking imperfection. This is why the technique choice below is inseparable
from the correctness argument, not just a performance one.

---

## 2. The theoretical landscape

### A. Sparse (lexical) retrieval

Represent documents and queries as term-weighted vectors over a fixed
vocabulary (TF-IDF, or its better-calibrated descendant BM25). A match exists
when terms overlap; relevance is a function of term frequency, inverse
document frequency, and document length normalization.

- **Strengths**: exact matches on names, acronyms, version numbers, and
  jargon a bi-encoder may blur ("Kubernetes" vs "K8s" vs "container
  orchestration" don't reliably collapse in embedding space the way a literal
  string match handles the first two). Zero training, zero inference cost,
  fully explainable (the matched terms *are* the explanation), no cold-start
  problem.
- **Weaknesses**: no notion of meaning. "How do I get better at NLP" and "text
  processing techniques" share almost no vocabulary and score near zero
  despite being nearly the same question. Vocabulary mismatch (synonymy,
  paraphrase) is the classical failure mode.

### B. Dense (semantic) retrieval

Encode query and document into a shared embedding space with a trained model
(bi-encoder), then rank by vector similarity, typically via approximate
nearest-neighbor search (HNSW, IVF, etc. — Chroma uses HNSW).

- **Strengths**: captures paraphrase and semantic similarity lexical matching
  cannot — "how do I break into ML" retrieves a "Machine Learning Fundamentals"
  course with no shared vocabulary. Query and document don't need overlapping
  words, only overlapping meaning.
- **Weaknesses**: independent encoding is also the limitation — a bi-encoder
  never sees query and document together, so it cannot model fine-grained
  interaction (e.g., negation, "not X but Y", precise numeric constraints).
  Rare/out-of-distribution terms (a brand-new library name) may embed
  poorly if unseen in training data. Requires an embedding model, a vector
  index, and (usually) a paid or self-hosted inference path — real
  infrastructure a keyword table doesn't need. Similarity scores across
  different queries aren't directly comparable, which is exactly why fusing
  them with sparse scores by raw magnitude is unsafe (motivating RRF, below).

### C. Hybrid retrieval — combining A and B

Running both and merging results is close to a strict improvement over either
alone for open-domain-ish querying, because the two retrievers fail in
different, largely uncorrelated ways: sparse fails on paraphrase, dense fails
on exact tokens. The cost is running two retrieval paths and deciding how to
merge their outputs — three common answers:

| Fusion method | How it works | Needs calibration? | Failure mode |
|---|---|---|---|
| **Reciprocal Rank Fusion (RRF)** | Sum of `1/(k+rank)` across lists | No — rank-based, scale-free | Ignores *how much* better rank 1 is than rank 2 within a list |
| **Linear score blending** (`α·dense + (1-α)·sparse`) | Weighted sum of raw scores | Yes — scores must be normalized to comparable ranges first | Wrong on any query where one retriever's score distribution shifts (short queries, empty sparse hits) |
| **CombSUM / CombMNZ** | Sum (or sum × #lists containing the doc) of normalized scores | Yes — per-query normalization | Same calibration burden as blending, slightly more robust to a doc missing from one list |

RRF is the standard choice specifically *because* it sidesteps calibration —
it is the right default whenever the two retrievers' scores are not on a
shared, meaningful scale, which is the normal case for sparse-vs-dense.

### D. Reranking stage options

A first-stage retriever (sparse, dense, or fused) is optimized for **recall
over a large pool cheaply**; a reranker is optimized for **precision over a
small pool expensively**. The spectrum of reranker choices, cheapest to most
expensive:

| Reranker | Mechanism | Sees query+doc jointly? | Cost | Determinism |
|---|---|---|---|---|
| **None (pass-through)** | Keep first-stage order | No | zero | deterministic |
| **Feature-based / classical LTR** (what this repo uses) | Hand-engineered features (term overlap, field hits, phrase match) combined by fixed or learned weights | Yes, by construction | ~μs–ms, pure CPU | deterministic, fully explainable per-feature |
| **Neural cross-encoder** (e.g. MiniLM/MS MARCO) | Transformer takes `[query, doc]` concatenated as one input, outputs a relevance score | Yes, learned interaction | ms-scale CPU/GPU inference, needs a model download + ML runtime | deterministic (same weights → same score) but not human-inspectable |
| **ColBERT / late interaction** | Per-token document embeddings, query-token-to-document-token max-similarity summed | Yes, at token granularity | Between bi-encoder and cross-encoder in cost; needs a specialized index | deterministic |
| **LLM pointwise/listwise scoring** | LLM assigns a score (or rank) per candidate given the query | Yes, with world knowledge and reasoning | One inference call per turn (or per candidate, if pointwise-per-item) | non-deterministic unless temperature=0 and even then not guaranteed stable across model versions |

A **true neural cross-encoder** is the textbook "second stage" in most modern
IR pipelines (it's what "cross-encoder reranking" usually refers to in the
literature) — it models term interaction *and* semantic similarity jointly,
typically outperforming both a bare bi-encoder and a feature-based scorer on
standard benchmarks (MS MARCO, BEIR). Its cost is a hard dependency: a
transformer runtime, model weights, and CPU/GPU inference time on every
query — which is the tradeoff §5 explains this codebase declined for its
catalog size.

### E. Beyond the basic pipeline — patterns not used here

Worth knowing even though none of these are in SmartReco:

- **Query expansion / rewriting** — reformulate the user's query (synonyms,
  spelling correction, adding related terms) before retrieval, to close the
  vocabulary gap sparse retrieval suffers from. SmartReco's retrieval widens
  its query differently: `rerank_query` lets the *reranker* score against the
  user's literal question while *retrieval* runs against a widened one
  (message + target role + recent turns) — a targeted version of the same
  idea, not a general expansion pass.
- **HyDE (Hypothetical Document Embeddings)** — ask an LLM to *write* a
  plausible answer to the query first, then embed that hypothetical answer
  and retrieve by similarity to it, instead of embedding the (often much
  shorter, differently-phrased) query. Improves recall when queries and
  documents are stylistically mismatched, at the cost of one extra LLM call
  before retrieval even starts.
- **Multi-hop / iterative retrieval** — retrieve, read, decide the answer
  needs another fact, retrieve again. Necessary when one query can't surface
  everything needed (e.g., comparing two courses requires two lookups).
  SmartReco's `refine_query` loop in the recommendation graph (capped at one
  iteration) is a narrow instance of this pattern, not general multi-hop.
- **Graph-based / structured retrieval** — traverse a knowledge graph or
  explicit relation edges (here: `prereq_ids` / `related_ids`, the "ladder")
  instead of, or alongside, similarity search. SmartReco uses the ladder for
  *display* (learning-path diagrams, "next step" cards) but not as a
  retrieval signal — the graph is real data, just not wired into ranking.
- **Self-RAG / agentic retrieval** — let the model decide *whether* to
  retrieve, *what* to query for, and *whether the results are good enough* to
  answer from, iteratively. SmartReco's `deterministic_grade` step (Python
  coverage check → LLM grader only if ambiguous) is a deliberately
  **cheaper, non-agentic** version of exactly this decision.

---

## 3. Comparison at a glance

**First-stage retrievers**

| | Sparse (FTS5/BM25) | Dense (embeddings) | Hybrid (this repo) |
|---|---|---|---|
| Exact/rare-term matching | Strong | Weak–moderate | Strong (inherited from sparse) |
| Paraphrase/semantic matching | Weak | Strong | Strong (inherited from dense) |
| Infra dependency | None (SQL only) | Embedding model + vector index | Both |
| Per-query cost | ~free | One embedding call + ANN search | Sum of both, run in parallel |
| Explainability | High (matched terms) | Low (opaque vector distance) | Mixed |
| Cold start (new/rare vocabulary) | Fails silently (zero hits) | Degrades gracefully (still finds *something* similar) | Whichever retriever still returns hits carries the query |
| Failure mode when unavailable | N/A (no external dependency) | Falls back to keyword-only | Degrades one tier, doesn't fail the request |

**Reranking modes**

| | None | Feature-based (this repo) | Neural cross-encoder | LLM |
|---|---|---|---|---|
| Joint query–doc scoring | No | Yes | Yes | Yes |
| Extra infra | None | None | Model runtime + weights | API access |
| Latency | 0 | ~1 ms | ms (CPU) – lower (GPU) | one network round trip |
| Reproducible score for identical input | N/A | Always | Always | Not guaranteed |
| Ceiling on ranking quality | = first stage | Bounded by hand-picked features | Higher — learns interactions no hand-written feature captures | Highest in principle — but scores can be noisy/inconsistent |
| Auditable ("why did X outrank Y") | N/A | Yes — per-feature breakdown | No — opaque weights | Partially — no reasoning trace by default |

---

## 4. Why this combination, for this system

Three constraints, from `SmartReco_Architecture_v2_FINAL.md` §0 and §3,
explain every choice above:

1. **Grounding is a hard requirement, not a nice-to-have.** The chat answer
   may only cite what retrieval returned. That makes retrieval *recall* (did
   the right course even make it into the candidate pool?) more
   safety-critical here than in a typical search product — hence hybrid
   rather than either retriever alone, since each covers the other's blind
   spot.
2. **Cost must scale with the catalog, not the ambition.** ~60 courses is not
   a corpus that needs — or benefits meaningfully from — a transformer
   cross-encoder's extra ranking power; the gap a real cross-encoder closes
   over a good feature-based scorer shrinks fast as the candidate pool
   shrinks, while the dependency cost (torch, a model download, CPU inference
   on every chat turn) doesn't. The deterministic scorer captures the useful
   *shape* (joint query–document scoring) at close to zero cost.
3. **Reproducibility matters wherever an answer is checked or trusted.**
   Sparse retrieval, RRF, and the feature-based reranker are all
   deterministic — identical input always produces identical output, which is
   what makes a wrong ranking debuggable and a fixed one verifiable by test.
   `llm` mode exists as the quality-maximizing option but is explicitly
   opt-in and falls back automatically, rather than being the default.

---

## 5. What wasn't chosen, and the honest tradeoff

- **Real neural cross-encoder (MiniLM/MS MARCO-style)** — would likely rank
  better on semantically subtle queries, at the cost of a `torch` dependency,
  a model download, and CPU inference latency on every chat turn, for a
  catalog small enough that the achievable gain is thin. Documented directly
  in `app/chat/rerank.py`'s module docstring as a deliberate rejection, not
  an oversight.
- **ColBERT / multi-vector retrieval** — token-level interaction would help
  most on long, information-dense documents where a single pooled embedding
  loses detail. Course descriptions here are short enough that a single
  dense vector per chunk (SmartReco already chunks per-objective/per-module,
  which is its own mitigation for this exact problem) captures most of the
  same benefit far more cheaply.
- **Always-on LLM reranking** — best raw quality, but non-deterministic and
  costs one model call per chat turn on top of the two already spent in the
  recommendation pipeline (§6 of the architecture doc) — directly against the
  system's stated efficiency thesis ("the expensive part runs only when
  cheap deterministic code has established it's needed").
- **HyDE** — not used anywhere in this codebase. Would plausibly help recall
  on very short or ambiguously-phrased chat questions, at the cost of an LLM
  call *before* retrieval can even begin (so it would sit upstream of, not
  replace, the current pipeline) and a paraphrase risk: a hypothetical answer
  the model invents could drift from what's actually being asked.
- **Graph-guided retrieval over the prereq/related ladder** — the data
  already exists (`prereq_ids`, `related_ids`) but isn't used as a ranking
  signal, only for downstream display. A future direction, not a rejected one.
- **MMR and other diversification techniques** — not used in chat retrieval at
  all. The *recommendation* pipeline (a different code path,
  `app/agent/nodes/fusion_rank.py`) does diversify, but by a category quota,
  not MMR. §6 below covers this in detail, since it's a distinct concern from
  everything above: retrieval and reranking answer "is this relevant?";
  diversification answers "given several relevant items, which subset is
  worth showing *together*?"

---

## 6. Diversification: MMR and other techniques

Relevance ranking and diversification solve different problems and are easy
to conflate. A reranker (§2D) asks *"how well does this one item answer the
query?"* independently per item. A diversifier asks *"given the ranked list I
already have, which subset of it is worth showing together?"* — a
list-level, not item-level, question. The two compose: diversify **after**
relevance ranking, over a pool the relevance stage has already filtered down,
never instead of it. A maximally diverse set of irrelevant items is worthless,
which is the central trap in evaluating this correctly (§7).

### 6.1 MMR (Maximal Marginal Relevance) — in detail

Introduced by Carbonell & Goldstein (1998), originally for summarization and
search result diversification. It builds the output list **greedily**, one
item at a time, trading off relevance to the query against similarity to
what's already been picked:

```text
MMR = argmax_{d ∈ R \ S}  [ λ · Sim₁(d, q)  −  (1 − λ) · max_{d' ∈ S} Sim₂(d, d') ]
```

- `R` — the candidate pool (e.g. the top-16 fused/reranked results).
- `S` — the set already selected, starts empty.
- `Sim₁(d, q)` — relevance of candidate `d` to query `q` (typically the score
  the retriever/reranker already computed — MMR reuses it, it doesn't
  recompute relevance).
- `Sim₂(d, d')` — similarity **between two candidates** (typically cosine
  similarity in the same embedding space retrieval used, or a lexical
  similarity like Jaccard over tags/terms if no embeddings are available).
- `λ ∈ [0, 1]` — the tradeoff knob. `λ = 1` is pure relevance ranking (MMR
  degenerates to the input order); `λ = 0` is pure diversity (ignores the
  query entirely, just spreads out). There is no principled way to derive
  `λ` from first principles — it is set empirically, typically in the
  `0.5`–`0.8` range for search/recommendation UIs where relevance should
  still dominate.

**Algorithm** (greedy, the standard implementation):

```text
S ← {}
while |S| < k and R \ S is non-empty:
    for each d in R \ S:
        marginal_gain(d) = λ · Sim₁(d, q) − (1−λ) · max_{d' ∈ S} Sim₂(d, d')
    S ← S ∪ { argmax marginal_gain }
return S
```

**Cost**: each of the `k` selection rounds scans the remaining pool and, for
every candidate, compares against every item already in `S` — `O(k · |R|)`
pairwise similarity evaluations in the naive form, `O(k² · |R|)` if `Sim₂` is
recomputed instead of cached incrementally (it shouldn't be — cache the max-
so-far per candidate and update it in O(1) after each pick). For a pool the
size of `RERANK_POOL` (16) and `top_k` of 5–6, this is trivially cheap —
milliseconds, no model call, same cost class as the deterministic
`cross_encoder` reranker already in this repo.

**Known limitations, stated plainly:**

- **Myopic, not globally optimal.** Greedy selection can lock in a locally
  good but globally suboptimal set — though for the specific class of
  objectives MMR belongs to (monotone submodular functions under a
  cardinality constraint), greedy selection is provably within a factor of
  `(1 − 1/e) ≈ 0.63` of the true optimum. That's *why* "just be greedy" isn't
  a shortcut here — it has a guarantee, not just a hope.
- **`λ` is global and query-blind.** A query with one obviously-correct
  answer ("the live RAG bootcamp with a cohort in September") gets hurt by
  diversification exactly as much as an ambiguous one ("something in AI") —
  MMR has no built-in notion of "this query doesn't need diversity." Some
  production systems make `λ` a function of query ambiguity signals (e.g.
  score spread among top candidates: a sharp drop-off after rank 1 suggests
  one clear answer, a flat top-5 suggests genuine ambiguity worth
  diversifying).
- **`Sim₂` needs *something* to compare candidates in** — either the same
  embeddings retrieval already produced (cheap: no new computation) or a
  hand-built similarity (tag overlap, category match), which starts to
  resemble the feature-based reranker this repo already has, just applied
  pairwise instead of query-wise.

### 6.2 Other diversification techniques

| Technique | Idea | Needs | Cost | Optimality |
|---|---|---|---|---|
| **Quota/attribute cap** (this repo, `fusion_rank.py`) | Hard cap on items sharing a discrete attribute (category), applied greedily down a fixed relevance ranking | A clean categorical field | O(n), trivial | None claimed — a UX rule, not an optimization |
| **MMR** (§6.1) | Greedy pick balancing relevance vs. similarity-to-selected | A pairwise similarity function (usually embeddings) | O(k·\|R\|) | (1−1/e)-approximate for submodular objectives |
| **Clustering-based** | Cluster the pool (k-means, hierarchical) on embeddings; take top-1 (or proportional-N) per cluster | Embeddings + a clustering step | O(n log n)–O(n²) depending on method | Depends on cluster quality, no formal guarantee |
| **Determinantal Point Process (DPP)** | Model a *joint* probability over subsets via a similarity kernel; likelihood of a subset ∝ det(kernel submatrix) — geometrically, the determinant is the volume spanned by the selected items' vectors, so near-duplicate vectors collapse the volume toward zero | A PSD similarity kernel (e.g. Gram matrix of embeddings) | Exact MAP inference is NP-hard; greedy approximate MAP is O(k·n) (same class as MMR), exact eigendecomposition is O(n³) | Models *set-level* diversity (not just each new item vs. the running set) — theoretically stronger than MMR's pairwise-to-selected view |
| **xQuAD / PM-2** | Explicitly diversify across *known* query aspects/subtopics rather than implicitly via similarity | Enumerated subtopics per query (from click logs, query logs, or taxonomy) | Similar to MMR once aspects are known | Strong when aspects are real and known; inapplicable otherwise |
| **Bandit-based exploration** | Diversify *across sessions over time*, not within one list — trade exploiting known-good items against exploring uncertain ones | A feedback loop (clicks/conversions) and an exploration policy (ε-greedy, UCB, Thompson sampling) | Ongoing, amortized over many requests | Regret-bound guarantees exist for standard bandit algorithms |

DPP is worth understanding even unused here because it fixes MMR's most
cited flaw: MMR only checks a new candidate against the *max* similarity to
anything already picked, so it can still admit near-duplicates of each other
as long as no single one dominates the comparison; a DPP's determinant
penalizes the *whole set's* redundancy jointly. The cost is real — production
systems using DPP (large-catalog recommenders) invest in it because their
candidate pools are enormous; for a ~60-course catalog and a 16-item pool, the
gap between MMR and DPP in practice is unlikely to be visible, which is the
same "cost doesn't buy enough at this scale" argument §5 makes about neural
cross-encoders.

### 6.3 Decision guide — when to use which

| Situation | Use |
|---|---|
| Small catalog, a clean categorical taxonomy already exists, need every decision to be explainable to a non-technical reader | **Quota/attribute cap** — what this repo does. Zero new infrastructure, and "why isn't course X shown" has a one-sentence answer. |
| Embeddings already computed at retrieval time, want diversity on actual *content* similarity rather than a coarse label, latency budget allows O(k·n) | **MMR** — reuses retrieval's own vectors, no new model, well-understood tuning knob. |
| Catalog/candidate pool is large, near-duplicate items are a known problem MMR keeps letting through, and the cost of a slightly heavier selection step is acceptable | **DPP** (greedy MAP inference specifically — exact inference is rarely worth it) |
| The query is genuinely ambiguous across a small number of *known* named senses (e.g. "python" the language vs. career-change context) | **xQuAD/PM-2** — but only if those senses are actually enumerable; forcing this framework onto queries without real discrete aspects adds complexity for no benefit |
| The concern is a user seeing the same recommendation shape every day/week, not redundancy within a single list | **Bandit-based exploration**, or the cheaper version this repo already has: `REPEAT_PENALTY` (`fusion_rank.py`, `-0.15` applied to anything in the user's previous current-recommendation set) — a fixed penalty rather than a learned exploration policy, but solving the same cross-session problem |
| The query has one clearly correct answer (sharp relevance drop-off after rank 1, or an intent that's inherently singular — "the course I already started") | **Disable diversification for this query.** This is a real decision point, not a default to fall back on only when nothing else fits — diversifying a request that wants exactly one answer actively makes the result worse. |

**For this codebase specifically**: the category cap is the right choice
today — a ~60-course catalog rarely has more than 2–3 genuinely redundant
courses in the same category in one candidate pool, so MMR's extra
machinery would mostly reproduce what the cap already achieves. It would
start to matter more if the catalog grew large enough that "same category"
stopped implying "similar enough to feel redundant," or if two courses in
*different* categories became near-duplicates in substance (a cross-category
failure mode the cap can't see and MMR — using content embeddings — can).

---

## 7. Evaluating retrieval and diversification reliably

This is the part most systems get wrong, and it's worth being precise about
*why*, not just listing metric names.

### 7.1 Relevance metrics don't measure diversity, and vice versa

Standard IR metrics — **Precision@k**, **Recall@k**, **MRR** (Mean Reciprocal
Rank, first-correct-answer position), **MAP** (Mean Average Precision),
**nDCG** (Normalized Discounted Cumulative Gain, the standard for graded
relevance) — all score a ranked list *as if every relevant item were
interchangeable*. A list of five near-duplicate, individually-relevant items
scores perfectly on nDCG while being a worse result for the person reading
it. Conversely, a metric that only measures diversity is trivially gameable:
five random unrelated items are maximally diverse and useless. **Neither
family is valid alone — report a relevance metric and a diversity metric
together, always**, or a "diversity improved" result is meaningless without
knowing what happened to relevance in the same change.

### 7.2 Diversity/redundancy-aware metrics

| Metric | Measures | Needs |
|---|---|---|
| **Intra-List Similarity (ILS)** | Average pairwise similarity among the returned top-k (lower = more diverse) | Only a similarity function — no relevance labels needed, which is why it's cheap but also why it must never be reported alone (see §7.1) |
| **α-nDCG** | nDCG variant that rewards covering multiple subtopics and explicitly discounts *redundant* coverage of a subtopic already satisfied | Subtopic/aspect judgments per query-document pair (expensive to collect) |
| **ERR-IA** (Expected Reciprocal Rank – Intent Aware) | Models a user scanning down the list, satisfied probabilistically as *distinct* intents/aspects get covered | Same subtopic judgments as α-nDCG — both from the TREC Web Track diversity task methodology |
| **Subtopic recall@k** | Fraction of a query's known subtopics that appear at all in the top k | Enumerated subtopics |
| **Catalog coverage** | Fraction of the full catalog (or of eligible items) that appears *anywhere* across many queries' top-k, over a time window | Nothing but logs — this is an aggregate/systemic metric (are we always showing the same 3 popular courses?), not a per-query one, and is the cheapest diversity signal to start with |
| **Novelty / serendipity** | How unexpected or non-obvious a shown item is, usually `-log(popularity)` of the item, or its distance from the user's known interest centroid | Popularity counts (already implicit in `events`) or an interest vector (already computed — `user_profiles.interests`) |

Subtopic-based metrics (α-nDCG, ERR-IA, subtopic recall) are the academically
"correct" way to measure diversity, but they need labeled aspects per query —
realistic at a search engine with a human rating pipeline, not realistic to
bootstrap for a small internal catalog. **ILS + catalog coverage + a
relevance metric, reported together**, is the honest, achievable substitute.

### 7.3 The ground-truth problem, and what to do without one

Getting real relevance judgments (a human saying "yes, course X genuinely
answers query Y") doesn't scale casually. Two practical paths:

**A. A small hand-labeled offline set.** With a catalog this size (~60
courses), labeling 2–3 relevant courses for a few dozen representative
queries is a few hours of work, not a research project. This buys a
repeatable offline check: compute nDCG@5 / Recall@5 *and* ILS@5 before and
after a ranking change, on the same fixed query set, so a change's effect on
both axes is visible in one table rather than inferred from vibes. This is
the cheapest reliable thing to do, and worth doing before trusting any
online number.

**B. Implicit signals from real usage** — what this codebase already logs.
The `events` table (`app/db/models.py`) already captures `rec_click`,
`rec_dismiss`, `product_dwell`, and `conversion` per recommendation card,
which is exactly the raw material for **implicit relevance**: a click is a
weak positive signal, a dismiss is a negative one, dwell time after a click
is a stronger positive, and a conversion (enrollment — now
`app/catalog/enrollment.py`) is closest to ground truth. This is real signal,
but it is **confounded by position bias** (§7.4) and must be corrected before
being trusted as if it were an unbiased relevance judgment.

### 7.4 Position bias, and why raw CTR-by-rank lies to you

Users click higher-ranked items more, independent of whether they're more
relevant — an item at rank 1 gets more attention purely by being at rank 1.
Comparing raw click-through rate before/after a ranking change is unreliable
*specifically* when the change reorders which items sit at which rank (which
is exactly what a diversification change does). Two standard fixes:

- **Inverse Propensity Scoring (IPS)** — weight each observed click by the
  inverse of the probability that position would have been examined at all,
  so a click at rank 5 counts for more than a click at rank 1 (it happened
  *despite* being harder to reach). Needs an estimated examination
  probability per rank, usually from historical click-position data.
- **Interleaving** (Team-Draft Interleaving) — instead of running two ranking
  algorithms in separate A/B buckets, merge their outputs into *one* list
  per request (alternating picks from each ranking, ties broken randomly)
  and attribute each click to whichever ranking contributed that item.
  Because both rankings are shown in the *same* list to the *same* user at
  the *same* time, position bias affects both rankings identically and
  cancels out of the comparison — this is why interleaving needs
  dramatically less traffic than a standard A/B test to reach significance,
  which matters a lot for an app without search-engine-scale traffic.

### 7.5 A/B testing and its statistical requirements

If comparing two ranking policies live (e.g. category-cap vs. MMR):

1. **Pick the primary metric before running the test**, not after looking at
   the data — e.g. `rec_click` rate or 7-day conversion rate. Deciding the
   metric post-hoc from whichever one moved is how false positives get
   published.
2. **Set guardrail metrics** that must not regress even if the primary metric
   improves — dismiss rate, session length, unsubscribe rate. A diversity
   change that raises clicks by being more novel-but-less-useful, and
   quietly raises dismissals too, is not a win.
3. **Compute required sample size (power analysis) before starting**, from
   the current baseline rate and the smallest effect size worth detecting.
   Skipping this and just "running it for a while" produces underpowered
   tests that report noise as signal — a real risk for an app at this scale:
   this codebase's own trigger policy requires `TRIGGER_MIN_EVENTS = 8`
   before generating even *one* recommendation set per user, which signals
   how thin per-user signal is here; a live ranking A/B would need to be
   sized honestly against actual traffic, not assumed to work at
   search-engine scale.
4. **Prefer interleaving over a straight A/B split when comparing two ranking
   functions specifically** (§7.4) — the sensitivity gain is largest exactly
   in the low-traffic regime this app is in.

### 7.6 Off-policy / counterfactual evaluation — the low-traffic-friendly option

Running a live experiment risks real users on an unproven change and needs
traffic this app may not have. The standard alternative is **off-policy
evaluation**: replay *already-logged* interactions (this codebase already
has them — `events`, `agent_runs`, `recommendations` with `is_current=false`
history preserved) and use an estimator (commonly IPS-based, or a learned
reward model) to predict how a *new* ranking policy would have performed on
*old* traffic, without ever deploying it. This is strictly weaker evidence
than a real A/B or interleaving test — the estimator has its own bias — but
it's the right first filter before spending real traffic on a live
experiment, and it costs nothing but the logs this app already writes.

### 7.7 Practical recipe for this codebase

1. **Offline, first**: hand-label ~20–30 representative chat queries and
   ~10–15 representative user profiles against the current catalog (a few
   hours). Compute nDCG@5 and Recall@5 (relevance) alongside ILS@5 and
   catalog coverage@20-queries (diversity) for the current category-cap
   approach, then again for an MMR variant behind a feature flag. Compare in
   one table. This alone answers "does MMR actually help *this* catalog" far
   more cheaply than shipping it and hoping.
2. **Online, once there's real traffic**: log which diversification policy
   served each recommendation set (the `Recommendation.trigger_reason` /
   `model_used` columns already establish the pattern of stamping provenance
   onto a stored result — a `diversity_policy` field would follow the same
   convention), and compare `rec_click` / `rec_dismiss` / conversion rates.
   Use interleaving over a straight split given the traffic scale, and treat
   a straight A/B's result as provisional until the power analysis in §7.5
   confirms the sample size actually supports the conclusion.
3. **Never ship on a single number.** Every comparison in both steps above
   reports a relevance metric and a diversity metric side by side — a
   diversity win that cost relevance, or a relevance win that collapsed
   diversity back to the pre-existing baseline, are both real outcomes worth
   seeing plainly rather than averaging away.
