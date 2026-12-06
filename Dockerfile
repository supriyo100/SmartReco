# SmartReco — FastAPI app image. Dependencies come from uv.lock (the single
# source of truth); the two ONNX models are baked in at build time so the
# container starts offline and never downloads at request time.

FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    FASTEMBED_CACHE_PATH=/models \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# ---- dependencies (cached layer: only invalidated by the lockfile) ----
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# ---- application ----
COPY . .
RUN uv sync --frozen --no-dev \
    && chmod +x docker-entrypoint.sh \
    && mkdir -p data/resumes data/outbox_mail /models \
    && useradd --create-home --uid 1000 smartreco \
    && chown -R smartreco:smartreco /app /models

USER smartreco
# Bake the embedding + cross-encoder models into the image: no download at
# container start, and the runtime needs no outbound network for retrieval.
RUN python -m app.rag.embed --warm
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/healthz', timeout=3)" || exit 1

ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
