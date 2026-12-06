"""Scheduled jobs take a Redis lock, so two app replicas (or an overlapping
slow run) never send the same digest twice."""
from __future__ import annotations

import redis.exceptions

from app.scheduler import jobs


async def test_job_lock_prevents_concurrent_run():
    async with jobs.job_lock("digest", 60) as first:
        async with jobs.job_lock("digest", 60) as second:
            assert first is True
            assert second is False


async def test_job_lock_is_released_after_the_run():
    async with jobs.job_lock("digest", 60) as got:
        assert got
    async with jobs.job_lock("digest", 60) as again:
        assert again


async def test_job_lock_does_not_release_someone_elses_lock(redis):
    """A run that outlived its TTL must not delete the lock a newer run holds."""
    async with jobs.job_lock("digest", 60) as got:
        assert got
        await redis.set("lock:digest", "another-holder")
    assert await redis.get("lock:digest") == "another-holder"


async def test_job_skips_when_lock_held(redis, monkeypatch):
    ran = []

    async def fake_digest():
        ran.append(1)

    monkeypatch.setattr("app.mail.digest.run_digest", fake_digest)
    await redis.set("lock:digest", "held-elsewhere")
    await jobs.daily_digest()
    assert ran == []
    await redis.delete("lock:digest")
    await jobs.daily_digest()
    assert ran == [1]


async def test_job_lock_skips_when_redis_down(monkeypatch):
    import app.cache as cache

    class _Down:
        def __getattr__(self, name):
            def _fail(*_a, **_k):
                raise redis.exceptions.ConnectionError("down")
            return _fail

    monkeypatch.setattr(cache, "_client", _Down())
    async with jobs.job_lock("digest", 60) as got:
        assert got is False
