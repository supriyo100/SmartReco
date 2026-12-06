"""The one Redis client: refresh-token families, the access denylist, rate
limits, and (later) token budgets and job locks.

Short socket timeouts on purpose. Every caller decides its own failure policy —
credential minting fails closed, rate limiting fails open — and that decision
is only worth anything if a dead Redis is noticed in half a second, not after
the OS connect timeout.
"""
from __future__ import annotations

from redis.asyncio import Redis

from app.config import settings

_client: Redis | None = None


def get_redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(settings.REDIS_URL, decode_responses=True,
                                 socket_timeout=0.5, socket_connect_timeout=0.5)
    return _client
