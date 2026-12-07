import os

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- LLM providers: primary, then local ---------------------------------
    # PRIMARY is any OpenAI-compatible endpoint (Groq by default; OpenAI,
    # Together, vLLM work unchanged). LOCAL is an Ollama daemon, opt-in. The
    # chain is primary -> local; with neither, every LLM feature degrades to
    # its deterministic template path (app/harness/llm.py: NoProviderAvailable).
    PRIMARY_API_KEY: str = ""
    PRIMARY_BASE_URL: str = "https://api.groq.com/openai/v1"
    MODEL_FAST: str = "openai/gpt-oss-20b"
    MODEL_WRITER: str = "openai/gpt-oss-120b"

    OLLAMA_ENABLED: bool = False
    OLLAMA_BASE_URL: str = "http://localhost:11434/v1"
    OLLAMA_MODEL_FAST: str = "qwen3.5:9b"
    OLLAMA_MODEL_WRITER: str = "qwen3.6:27b"

    # --- Chat agent middleware: cost and loop guards -------------------------
    # Tightened from 4/6/3: a normal turn needs at most one search-then-answer
    # round plus one clarify-then-retry (SYSTEM_PROMPT rule 11 already tells
    # the model not to blind-retry a rejected search). These are the graceful
    # caps — ModelCallLimitMiddleware ends the turn with whatever answer
    # exists so far rather than crashing, unlike RECURSION_LIMIT below, which
    # is a hard safety net and must stay strictly above these.
    CHAT_MODEL_CALL_LIMIT_PER_TURN: int = 3
    CHAT_TOOL_CALL_LIMIT_PER_TURN: int = 4
    CHAT_SEARCH_CALL_LIMIT_PER_TURN: int = 2




    # --- Postgres connection pool (Task 3) ---------------------------------
    # Explicit, so the numbers are a decision rather than library defaults:
    # 10 steady connections + 20 burst, wait 30 s for one, recycle after 30 min
    # (below typical server/LB idle timeouts), pre-ping to drop dead sockets.
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800

    # --- Redis: refresh tokens, denylist, rate limits, budgets, job locks ---
    REDIS_URL: str = "redis://localhost:6379/0"

    # --- Auth tokens (Task 7) -------------------------------------------------
    JWT_SECRET: str = "dev-change-me"
    ACCESS_TTL_S: int = 900          # 15 min
    REFRESH_TTL_S: int = 604_800     # 7 days

    # --- Catalog source -------------------------------------------------------
    # "synthetic" = data/synthetic (default, ~150 generated courses);
    # "original"  = data/data_1 (the 12 hackathon courses).
    CATALOG: str = "synthetic"

    # --- Local retrieval models (fastembed / ONNX, no torch) -----------------
    RAG_EMBED_MODEL: str = "BAAI/bge-small-en-v1.5"
    EMBED_DIM: int = 384
    RERANK_MODEL: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    # SPLADE learned-sparse retriever, fused into RRF beside full text and
    # dense vectors (app/rag/sparse.py). RAG_SPARSE switches it into search().
    RAG_SPARSE_MODEL: str = "prithivida/Splade_PP_en_v1"
    RAG_SPARSE: bool = False

    # --- Harness budget -------------------------------------------------------
    # Per user per UTC day, counted in Redis by app/harness/budget.py.
    DAILY_TOKEN_BUDGET: int = 50_000
    # USD per 1M tokens (input, output). Approximate, as of 2026-12 — a
    # dashboard number, not an invoice.
    MODEL_PRICES: dict[str, tuple[float, float]] = {
        "openai/gpt-oss-120b": (0.15, 0.60),
        "openai/gpt-oss-20b": (0.075, 0.30),
        "llama-3.3-70b-versatile": (0.59, 0.79),
    }

    # --- Observability (Task 11) ---------------------------------------------
    # Empty endpoint = tracing is a no-op. Langfuse is enabled only when both
    # keys are set.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    OTEL_SERVICE_NAME: str = "smartreco"
    LANGFUSE_HOST: str = "http://localhost:3000"
    LANGFUSE_PUBLIC_KEY: str = ""
    LANGFUSE_SECRET_KEY: str = ""

    SECRET_KEY: str = "dev"
    DATABASE_URL: str = "postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco"
    ENV: str = "development"

    # A course description reaching a prompt (chat's _fmt_course, generate's
    # _fmt, rerank's _llm_rerank listing) used to be truncated at three
    # different lengths — 280/200/160 — tuned locally at each call site with
    # no shared budget behind the numbers (docs/history/plan.md §6/§8). One constant now.
    PROMPT_DESCRIPTION_CHARS: int = 200

    RERANK_MODE: str = "cross_encoder"   # fusion | heuristic | cross_encoder | llm
    FINGERPRINT_COS_THRESHOLD: float = 0.15
    TRIGGER_MIN_EVENTS: int = 8
    TRIGGER_DEBOUNCE_S: int = 90
    REC_STALE_HOURS: int = 6
    COLD_START_MIN_EVENTS: int = 3

    SCHEDULER_ENABLED: bool = True
    DIGEST_HOUR: int = 16
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASS: str = ""
    # Envelope defaults. MAIL_FROM falls back to SMTP_USER because Gmail
    # rewrites a From: that isn't the authenticated account anyway — setting
    # them apart only produces mail that looks spoofed to the receiver.
    MAIL_FROM: str = ""
    MAIL_FROM_NAME: str = "SmartReco"
    # Absolute base for links inside emails. A relative href is meaningless in
    # an inbox, so every URL the templates emit is built from this.
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    # Re-engagement threshold: days of silence before a user is considered idle.
    REENGAGE_AFTER_DAYS: int = 7

    @property
    def smtp_configured(self) -> bool:
        """True when a real send is possible.

        Absence of credentials is a supported mode, not an error: the mailer
        falls back to writing the rendered message to disk. That keeps tests,
        CI, and a laptop demo working without a secret, and it means a missing
        password degrades to 'the digest is on disk' rather than a stack trace
        inside a scheduler job at 16:00.
        """
        return bool(self.SMTP_HOST and self.SMTP_USER and self.SMTP_PASS)

    @property
    def mail_from(self) -> str:
        return self.MAIL_FROM or self.SMTP_USER or "smartreco@localhost"

    LANGSMITH_TRACING: bool = False
    LANGSMITH_API_KEY: str = ""
    LANGSMITH_PROJECT: str = "smartreco"
    LANGSMITH_ENDPOINT: str = "https://api.smith.langchain.com"




settings = Settings()


# Shipped defaults and .env.example placeholders: public, so anyone could sign
# an admin JWT with them. Fine on a laptop; refused anywhere else.
_PLACEHOLDER_SECRETS = {"", "dev", "dev-change-me", "change_me_long_random",
                        "change-me-to-a-long-random-string"}


def insecure_secrets() -> list[str]:
    """Signing secrets still at a public default, outside development/test."""
    if settings.ENV in ("development", "test"):
        return []
    return [k for k in ("JWT_SECRET", "SECRET_KEY")
            if getattr(settings, k) in _PLACEHOLDER_SECRETS or len(getattr(settings, k)) < 16]

# pydantic-settings reads .env into `settings` only — it never touches
# os.environ. LangChain/LangSmith's tracing is activated purely by reading
# the process environment at call time, so without this, LANGSMITH_TRACING=1
# in .env silently does nothing (verified: traces never reached the LangSmith
# project despite the key being configured). Both the current (LANGSMITH_*)
# and legacy (LANGCHAIN_*) var names are set since different langchain/
# langsmith versions check different ones.
if settings.LANGSMITH_TRACING and settings.LANGSMITH_API_KEY:
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGSMITH_API_KEY", settings.LANGSMITH_API_KEY)
    os.environ.setdefault("LANGSMITH_ENDPOINT", settings.LANGSMITH_ENDPOINT)
    os.environ.setdefault("LANGSMITH_PROJECT", settings.LANGSMITH_PROJECT)
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
    os.environ.setdefault("LANGCHAIN_API_KEY", settings.LANGSMITH_API_KEY)
    os.environ.setdefault("LANGCHAIN_ENDPOINT", settings.LANGSMITH_ENDPOINT)
    os.environ.setdefault("LANGCHAIN_PROJECT", settings.LANGSMITH_PROJECT)
