import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.exceptions import RedisError

from app.admin.routes import router as admin_router
from app.approvals.routes import router as approvals_router
from app.auth.deps import identity_middleware, verify_csrf
from app.auth.routes import api_router as auth_api_router
from app.auth.routes import router as auth_router
from app.catalog.routes import router as catalog_router
from app.chat.routes import router as chat_router
from app.config import settings
from app.observability import setup_observability, shutdown_observability
from app.profiles.routes import router as profile_router
from app.tracking.queue import writer_loop
from app.tracking.routes import router as tracking_router
from app.web.routes import router as web_router
from fastapi import Depends, FastAPI, Request


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.config import insecure_secrets

    if bad := insecure_secrets():
        raise RuntimeError(f"refusing to start with ENV={settings.ENV}: {', '.join(bad)} "
                           "still at a public default; set a long random value")
    from app.admin.secrets_store import load_persisted_settings
    # Admin-saved key/model overrides (app/admin/routes.py settings_page) win
    # over whatever .env loaded at import time — must run before the model
    # check below, or a key saved yesterday is ignored until this reads it.
    await load_persisted_settings()

    # One pool for LangGraph chat checkpoints (HITL pauses survive restarts).
    from app.chat import checkpoint
    await checkpoint.get_checkpointer()

    writer = asyncio.create_task(writer_loop())
    scheduler = None
    if settings.SCHEDULER_ENABLED:
        from app.scheduler.jobs import build_scheduler  # noqa: WPS433
        scheduler = build_scheduler()
        scheduler.start()
    if settings.PRIMARY_API_KEY:
        from app.harness.llm import check_models_at_startup
        asyncio.create_task(check_models_at_startup())
    yield
    if scheduler:
        scheduler.shutdown(wait=False)
    writer.cancel()
    await checkpoint.shutdown()
    shutdown_observability()


app = FastAPI(title="SmartReco", lifespan=lifespan)
# Metrics + /metrics always; tracing and Langfuse only when configured.
setup_observability(app)
app.mount("/static", StaticFiles(directory="app/web/static"), name="static")

# Runs before every route: fills request.state.{user_id, role, session_id},
# which /api/events already reads. Must be registered before the routers.
app.middleware("http")(identity_middleware)

# Double-submit CSRF on every router a browser posts to with cookies. Not on
# the token API (JSON credentials, no cookies) nor /api/events, which the
# tracker sends with navigator.sendBeacon — it cannot set headers, and it only
# appends the sender's own behaviour events.
csrf = [Depends(verify_csrf)]
app.include_router(auth_api_router)
app.include_router(auth_router, dependencies=csrf)
app.include_router(admin_router, dependencies=csrf)   # every route behind require_role("admin")
app.include_router(approvals_router, dependencies=csrf)
app.include_router(web_router, dependencies=csrf)
app.include_router(profile_router, dependencies=csrf)
app.include_router(tracking_router)
app.include_router(chat_router, dependencies=csrf)
app.include_router(catalog_router, dependencies=csrf)  # last: owns "/" and "/course/{slug}"


@app.exception_handler(RedisError)
async def session_store_down(request: Request, exc: RedisError):
    """Anything that reached here needed Redis to stay safe (issuing or
    rotating credentials): fail closed, and say so."""
    logging.getLogger("auth").error("session store unavailable: %s", exc)
    return JSONResponse({"detail": "session store unavailable"}, status_code=503)


@app.get("/healthz")
@app.get("/health")   # ▲B9 alias — deploy platforms probe either
async def healthz():
    return {"ok": True, "env": settings.ENV}
