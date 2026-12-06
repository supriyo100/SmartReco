"""APScheduler jobs.

Every job body runs under `job_lock` (Redis SET NX EX), so several app
replicas can each run a scheduler and a job still executes once per slot.
"""
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.cache import get_redis
from app.config import settings

log = logging.getLogger("scheduler")


def build_scheduler() -> AsyncIOScheduler:
    sched = AsyncIOScheduler(timezone="Asia/Kolkata")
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


@asynccontextmanager
async def job_lock(name: str, ttl_s: int) -> AsyncIterator[bool]:
    """Yield True if this process holds `lock:{name}` for up to ttl_s seconds.

    Released only by its holder (token compare), so a run that outlived its TTL
    cannot delete a newer run's lock. Redis down -> False: a skipped run is
    retried at the next slot, a duplicated digest cannot be unsent.
    """
    from redis.exceptions import RedisError

    key, token = f"lock:{name}", uuid.uuid4().hex
    r = get_redis()
    try:
        got = bool(await r.set(key, token, nx=True, ex=ttl_s))
    except RedisError as exc:
        log.warning("job %s skipped, lock unavailable: %s", name, exc)
        got = False
    try:
        yield got
    finally:
        if got:
            try:
                if await r.get(key) == token:
                    await r.delete(key)
            except RedisError:
                pass              # expires on its own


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
    async with job_lock("nightly", 3600) as held:
        if not held:
            return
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
    from app.mail import digest

    async with job_lock("digest", 3600) as held:
        if not held:
            return
        try:
            await digest.run_digest()
        except Exception:
            log.exception("digest run failed")


async def weekly_reengage():
    """Nudge users idle for REENGAGE_AFTER_DAYS days."""
    from app.mail import digest

    async with job_lock("reengage", 3600) as held:
        if not held:
            return
        try:
            await digest.run_reengage()
        except Exception:
            log.exception("reengage run failed")
