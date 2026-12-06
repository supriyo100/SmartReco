"""7 replayable personas, with relevance labels declared in advance.

Each persona is a behaviour stream (events, backdated so the dual-horizon
decay is actually exercised) plus a declared profile, plus a ground-truth
label set — and the labels are written here, from the catalog's own
categories, levels and prices, *before* any system runs. That ordering is the
whole point: a label derived from what the ranker returned measures nothing
but the ranker's agreement with itself.

Nothing here is LLM-graded. Judgements a model would have to make ("is this
course good for a career switcher") are instead reduced to facts the catalog
already asserts: category, level, price. Those are checkable by reading the
JSON, which is what makes a disagreement about a label resolvable.

Two personas exist to test something other than ranking quality:

  no_intent_browser  must NOT trigger a run at all. It is the planner's test
                     (§5.2) — a system that generates for this persona has
                     produced a popularity list with an LLM caption, which is
                     the failure this project exists to avoid.
  two_interests      must return BOTH of its categories in the top 5. This is
                     the multi-query + RRF design under test (retrieve.py
                     §3.1): a single blended query returns whatever sits
                     nearest the meaningless midpoint of two interests, and
                     fails this persona by construction.

Catalog assumed: data/data_1 — 12 courses across 5 categories. Every slug
below is asserted to exist by tests/test_evals.py, so a rename in the catalog
fails the suite rather than silently scoring against a course that is gone.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from evals.metrics import GAIN_PRIMARY, GAIN_SECONDARY

# --- catalog shorthand ------------------------------------------------------
# Named rather than inlined so a slug appears exactly once per persona and a
# typo is a NameError at import, not a silently-zero relevance label.

AGENTOPS = "agentic-ai-agentops-bootcamp-3-0"                       # Agentic AI, int, 8000
AGENTIC_CLOUD = "agentic-ai-genai-cloud-bootcamp"                   # Agentic AI, int, 4500
AGENTIC_LANGGRAPH = "complete-agentic-ai-bootcamp-langgraph-langchain"  # Agentic AI, int
E2E_PROJECTS = "end-to-end-production-grade-projects-subscription"  # MLOps, int, 9000
FULLSTACK_GENAI = "full-stack-genai-agentic-ai-bootcamp"            # GenAI, int, 8000
GENAI_EVERYONE = "generative-ai-for-everyone-professionals-and-leaders"  # GenAI, beg, 6500
LLMOPS = "llmops-industry-ready-projects"                           # MLOps, int, 6500
NO_CODE = "modern-no-code-ai-route-ai-generalist-to-ai-builder"     # GenAI, beg, 7500
PROD_LLM = "production-ai-llm-engineering"                          # GenAI, adv, 13000
DS_AI_ENG = "ultimate-data-science-ai-engineering-3-0"              # Data Science, beg, 12000
DS_GENAI = "ultimate-data-science-genai-bootcamp-2-0"               # Data Science, beg, 10000
RAG = "ultimate-rag-bootcamp"                                       # GenAI, int, 6999

CAT_AGENTIC = "Agentic AI"
CAT_MLOPS = "MLOps / LLMOps"
CAT_GENAI = "GenAI / LLM Engineering"
CAT_DS = "Data Science"


def ev(type_: str, hours_ago: float, slug: str = "", *,
       dwell_ms: int | None = None, query: str = "",
       meta: dict | None = None) -> dict:
    """One replayable event. `hours_ago` is what makes decay observable —
    a persona whose events all land at t=0 cannot distinguish the long and
    short horizons, and the whole interest model is that distinction."""
    return {"type": type_, "slug": slug, "hours_ago": hours_ago,
            "dwell_ms": dwell_ms, "query": query, "meta": meta or {}}


@dataclass
class Persona:
    key: str
    summary: str

    # Declared profile — what the person told us.
    target_role: str = ""
    goals: str = ""
    experience_years: int | None = None
    budget_max: float | None = None
    skills: list[str] = field(default_factory=list)

    # ATS output. Empty missing_skills means no resume was uploaded, and
    # `gap_match` must then contribute nothing rather than inventing evidence.
    missing_skills: list[str] = field(default_factory=list)
    ats_score: int | None = None

    events: list[dict] = field(default_factory=list)

    # Ground truth: slug -> gain. Declared above, never inferred.
    relevant: dict[str, float] = field(default_factory=dict)

    # Machine-checkable assertions, evaluated by tests/test_evals.py.
    expect: dict = field(default_factory=dict)

    @property
    def relevant_slugs(self) -> set[str]:
        return {slug for slug, gain in self.relevant.items() if gain > 0}


PERSONAS: dict[str, Persona] = {}


def _add(p: Persona) -> Persona:
    PERSONAS[p.key] = p
    return p


# --- 1. career switcher -----------------------------------------------------
_add(Persona(
    key="career_switcher",
    summary="Non-technical, moving into AI. No resume yet, browsing beginner material.",
    target_role="Generative AI Engineer",
    goals="move into an AI role from a non-technical background",
    experience_years=0,
    events=[
        ev("search", 30.0, query="how to get started in AI"),
        ev("product_view", 29.0, GENAI_EVERYONE),
        ev("product_dwell", 28.8, GENAI_EVERYONE, dwell_ms=95_000),
        ev("product_view", 26.0, DS_GENAI),
        ev("product_dwell", 25.8, DS_GENAI, dwell_ms=61_000),
        ev("search", 6.0, query="beginner ai course no experience"),
        ev("product_view", 5.0, NO_CODE),
        ev("product_dwell", 4.8, NO_CODE, dwell_ms=120_000),
        ev("scroll_depth", 4.7, NO_CODE, meta={"depth": 75}),
        ev("product_view", 2.0, GENAI_EVERYONE),
    ],
    relevant={
        GENAI_EVERYONE: GAIN_PRIMARY,
        NO_CODE: GAIN_PRIMARY,
        DS_GENAI: GAIN_PRIMARY,
        DS_AI_ENG: GAIN_SECONDARY,
        FULLSTACK_GENAI: GAIN_SECONDARY,   # a stretch, but not a mistake to show
    },
    expect={
        "min_precision": 0.60,
        "min_ndcg": 0.60,
        # An advanced ₹13,000 course to someone with zero experience is the
        # level_fit term failing in the most visible way available.
        "forbidden_in_top": (3, {PROD_LLM}),
    },
))

# --- 2. advanced practitioner ----------------------------------------------
_add(Persona(
    key="advanced_practitioner",
    summary="8 years ML. Resume uploaded; gaps are production/agent tooling.",
    target_role="Generative AI Engineer",
    goals="ship LLM systems to production and own the evaluation story",
    experience_years=8,
    skills=["python", "pytorch", "docker", "aws", "sql"],
    missing_skills=["langgraph", "evaluation", "observability"],
    ats_score=71,
    events=[
        ev("search", 40.0, query="llm evaluation in production"),
        ev("product_view", 39.0, LLMOPS),
        ev("product_dwell", 38.7, LLMOPS, dwell_ms=180_000),
        ev("product_view", 20.0, E2E_PROJECTS),
        ev("product_dwell", 19.8, E2E_PROJECTS, dwell_ms=140_000),
        ev("search", 3.0, query="production grade llm engineering"),
        ev("product_view", 2.5, PROD_LLM),
        ev("product_dwell", 2.3, PROD_LLM, dwell_ms=210_000),
        ev("cta_click", 2.0, PROD_LLM),
    ],
    relevant={
        PROD_LLM: GAIN_PRIMARY,
        LLMOPS: GAIN_PRIMARY,
        E2E_PROJECTS: GAIN_PRIMARY,
        AGENTOPS: GAIN_SECONDARY,
        AGENTIC_LANGGRAPH: GAIN_SECONDARY,   # closes the stated langgraph gap
    },
    expect={
        "min_precision": 0.60,
        "min_ndcg": 0.65,
        # Recommending "Generative AI for Everyone" to someone eight years in
        # is the level_fit term failing in the other direction.
        "forbidden_in_top": (3, {GENAI_EVERYONE, NO_CODE}),
    },
))

# --- 3. budget-constrained beginner ----------------------------------------
_add(Persona(
    key="budget_beginner",
    summary="New to AI and has stated a hard budget. Budget is a filter, not a hint.",
    target_role="AI Engineer",
    goals="learn enough to build something real without overspending",
    experience_years=1,
    budget_max=7600.0,
    events=[
        ev("search", 22.0, query="affordable ai bootcamp"),
        ev("product_view", 21.0, GENAI_EVERYONE),
        ev("product_dwell", 20.8, GENAI_EVERYONE, dwell_ms=88_000),
        ev("product_view", 8.0, NO_CODE),
        ev("product_dwell", 7.8, NO_CODE, dwell_ms=70_000),
        ev("category_filter", 7.0, meta={"category": CAT_GENAI}),
        ev("product_view", 1.5, RAG),
    ],
    relevant={
        GENAI_EVERYONE: GAIN_PRIMARY,
        NO_CODE: GAIN_PRIMARY,
        RAG: GAIN_SECONDARY,
        LLMOPS: GAIN_SECONDARY,
    },
    expect={
        "min_precision": 0.40,
        # The load-bearing one. A stated budget is applied as a SQL filter, so
        # a single over-budget card is a correctness bug, not a ranking miss.
        "max_price": 7600.0,
    },
))

# --- 4. no-intent browser ---------------------------------------------------
_add(Persona(
    key="no_intent_browser",
    summary="Three idle page views, nothing declared. The planner must decline.",
    events=[
        ev("page_view", 5.0),
        ev("page_view", 4.5),
        ev("page_view", 4.0),
    ],
    relevant={},
    expect={
        # Not a ranking assertion — a *cost* assertion. Generating here would
        # spend a model call to produce a popularity list.
        "must_not_trigger": True,
        "trigger_reason": "cold_start_floor",
    },
))

# --- 5. confused searcher ---------------------------------------------------
_add(Persona(
    key="confused",
    summary="Searches contradict each other; sustained dwell is all in one place.",
    target_role="AI Engineer",
    experience_years=2,
    events=[
        # Query text pulls in three directions...
        ev("search", 30.0, query="data science roadmap"),
        ev("search", 18.0, query="mlops career path"),
        ev("search", 9.0, query="python basics for beginners"),
        # ...but every sustained read is Agentic AI. interests.py deliberately
        # does not mine categories from query text (that is retrieval's job),
        # so the vector must follow the dwell, not the searches.
        ev("product_view", 29.0, AGENTIC_LANGGRAPH),
        ev("product_dwell", 28.5, AGENTIC_LANGGRAPH, dwell_ms=240_000),
        ev("product_view", 17.0, AGENTOPS),
        ev("product_dwell", 16.5, AGENTOPS, dwell_ms=190_000),
        ev("product_view", 4.0, AGENTIC_CLOUD),
        ev("product_dwell", 3.5, AGENTIC_CLOUD, dwell_ms=155_000),
        ev("scroll_depth", 3.4, AGENTIC_CLOUD, meta={"depth": 100}),
    ],
    relevant={
        AGENTIC_LANGGRAPH: GAIN_PRIMARY,
        AGENTOPS: GAIN_PRIMARY,
        AGENTIC_CLOUD: GAIN_PRIMARY,
        FULLSTACK_GENAI: GAIN_SECONDARY,
    },
    expect={
        "min_precision": 0.40,
        # The behavioural signal must win over the stated one.
        "top_interest_category": CAT_AGENTIC,
    },
))

# --- 6. price sensitive -----------------------------------------------------
_add(Persona(
    key="price_sensitive",
    summary="Experienced, but hard-capped on price. Tests the filter under real interest.",
    target_role="AI Engineer",
    goals="upskill without a large outlay",
    experience_years=3,
    budget_max=7000.0,
    missing_skills=["rag", "langgraph"],
    ats_score=58,
    events=[
        ev("search", 26.0, query="rag course"),
        ev("product_view", 25.0, RAG),
        ev("product_dwell", 24.7, RAG, dwell_ms=170_000),
        # An expensive course they looked at and did not come back to. It must
        # not be recommended: interest alone cannot override a stated budget.
        ev("product_view", 12.0, PROD_LLM),
        ev("product_view", 3.0, AGENTIC_CLOUD),
        ev("product_dwell", 2.8, AGENTIC_CLOUD, dwell_ms=95_000),
    ],
    relevant={
        RAG: GAIN_PRIMARY,
        AGENTIC_CLOUD: GAIN_PRIMARY,
        LLMOPS: GAIN_SECONDARY,
        GENAI_EVERYONE: GAIN_SECONDARY,
    },
    expect={
        "min_precision": 0.40,
        "max_price": 7000.0,
        "forbidden_in_top": (5, {PROD_LLM}),   # ₹13,000, browsed, still excluded
    },
))

# --- 7. two interests -------------------------------------------------------
_add(Persona(
    key="two_interests",
    summary="Genuinely split between two areas. Both must survive into the set.",
    target_role="Generative AI Engineer",
    goals="build agents and run them in production",
    experience_years=4,
    missing_skills=["langgraph", "observability"],
    ats_score=64,
    events=[
        # Interleaved deliberately: a design that averages the two interests
        # into one query vector points at neither.
        ev("product_view", 34.0, AGENTIC_LANGGRAPH),
        ev("product_dwell", 33.6, AGENTIC_LANGGRAPH, dwell_ms=150_000),
        ev("product_view", 31.0, LLMOPS),
        ev("product_dwell", 30.6, LLMOPS, dwell_ms=145_000),
        ev("product_view", 15.0, AGENTOPS),
        ev("product_dwell", 14.6, AGENTOPS, dwell_ms=160_000),
        ev("product_view", 11.0, E2E_PROJECTS),
        ev("product_dwell", 10.6, E2E_PROJECTS, dwell_ms=155_000),
        ev("search", 5.0, query="langgraph agents in production"),
        ev("product_view", 4.0, AGENTIC_CLOUD),
        ev("product_dwell", 3.6, AGENTIC_CLOUD, dwell_ms=140_000),
    ],
    relevant={
        AGENTIC_LANGGRAPH: GAIN_PRIMARY,
        AGENTOPS: GAIN_PRIMARY,
        AGENTIC_CLOUD: GAIN_PRIMARY,
        LLMOPS: GAIN_PRIMARY,
        E2E_PROJECTS: GAIN_PRIMARY,
        FULLSTACK_GENAI: GAIN_SECONDARY,
    },
    expect={
        "min_precision": 0.60,
        "min_ndcg": 0.60,
        # THE assertion this persona exists for.
        "must_include_categories": {CAT_AGENTIC, CAT_MLOPS},
    },
))


# Personas whose event stream is meant to reach the ranker at all. The planner
# test is excluded from ranking aggregates so its zeroes cannot be read as a
# ranking failure.
RANKING_PERSONAS = [p for p in PERSONAS.values() if p.relevant]

ALL_SLUGS = [
    AGENTOPS, AGENTIC_CLOUD, AGENTIC_LANGGRAPH, E2E_PROJECTS, FULLSTACK_GENAI,
    GENAI_EVERYONE, LLMOPS, NO_CODE, PROD_LLM, DS_AI_ENG, DS_GENAI, RAG,
]
