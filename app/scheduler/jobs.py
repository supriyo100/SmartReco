"""APScheduler jobs. SINGLE WORKER ONLY (uvicorn --workers 1) — arch trap #3."""
import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import settings

log = logging.getLogger("scheduler")


def build_scheduler() -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone="Asia/Kolkata")
    # 30s outbox drain: SQL→Chroma convergence (▲A5 batch embeds, ▲B7 per-item
    # retry). max_instances=1 + coalesce so a drain slower than 30s cannot
    # overlap itself and embed the same product twice concurrently.
    sched.add_job(drain_outbox, "interval", seconds=30, id="outbox_drain",
                  max_instances=1, coalesce=True)
    # 15m stale-rec refresh for active users — TODO
    sched.add_job(nightly_maintenance, "cron", hour=3, id="nightly")
    # DIGEST_HOUR digest (arch v2 §8). Idempotent through DigestLog's
    # (user_id, sent_date) unique constraint, so a restart at 16:01 cannot
    # double-send — which is what makes it safe to register unconditionally
    # rather than keeping it behind the manual trigger.
    sched.add_job(daily_digest, "cron", hour=settings.DIGEST_HOUR, minute=0,
                  id="digest", max_instances=1, coalesce=True,
                  misfire_grace_time=3600)
    # Weekly idle sweep. Monday morning: a nudge landing on a weekend gets
    # buried under the weekend's mail before anyone opens it.
    sched.add_job(weekly_reengage, "cron", day_of_week="mon", hour=10, minute=0,
                  id="reengage", max_instances=1, coalesce=True,
                  misfire_grace_time=6 * 3600)
    return sched


async def drain_outbox():
    """Replay pending product writes into Chroma (§3.4 dual-write).

    Exceptions are swallowed deliberately: an APScheduler job that raises is
    logged and the SCHEDULE CONTINUES, but a job raising every 30s buries the
    log. drain_once already handles per-row failure and records the error on
    the row itself, so anything reaching here is unexpected and worth one line.
    """
    from app.catalog.outbox import drain_once

    try:
        report = await drain_once()
    except Exception:
        log.exception("outbox drain failed")
        return
    if report.get("upserted") or report.get("deleted") or report.get("failed"):
        log.info("outbox drain: %s", report)


async def nightly_maintenance():
    """Drop anonymous behaviour events older than 90 days.

    Anonymous events are only useful until they are stitched to an account at
    login; after 90 days that is not going to happen, and keeping them is
    retained personal data with no purpose.
    """
    from datetime import datetime, timedelta

    from sqlalchemy import delete

    from app.db.models import Event
    from app.db.session import session_scope

    cutoff = datetime.utcnow() - timedelta(days=90)
    try:
        async with session_scope() as s:
            await s.execute(delete(Event).where(Event.user_id.is_(None), Event.ts < cutoff))
    except Exception:
        log.exception("nightly maintenance failed")


async def daily_digest():
    """Send the daily digest at DIGEST_HOUR (arch v2 §8).

    Imported inside the function, like the other jobs here, so that a broken
    mail template can never stop the app from booting — it fails at 16:00 with
    a logged traceback instead of at startup.
    """
    from app.mail.digest import run_digest

    try:
        await run_digest()
    except Exception:
        log.exception("digest run failed")


async def weekly_reengage():
    """Nudge users idle for REENGAGE_AFTER_DAYS days."""
    from app.mail.digest import run_reengage

    try:
        await run_reengage()
    except Exception:
        log.exception("reengage run failed")
