"""Per-user daily token budget, counted in Redis.

    budget:{user_id}:{YYYYMMDD}  ->  tokens used today (UTC), expires after 2 days

`check_and_charge` refuses before spending once a user is at or over
DAILY_TOKEN_BUDGET, then adds what a call actually used. The check is
deliberately "already over?", not "would this call go over?" — a call's size
is unknown until it returns, and refusing a user with 200 tokens left helps
nobody.

Fails OPEN when Redis is down (state.degraded=True, logged): the budget
protects spend, and a cache outage should not also become a chat outage.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.exceptions import RedisError

from app.cache import get_redis
from app.config import settings

log = logging.getLogger("harness.budget")


class BudgetExceeded(Exception):
    def __init__(self, state: BudgetState):
        super().__init__(f"daily token budget used: {state.used}/{state.limit}")
        self.state = state


@dataclass(frozen=True)
class BudgetState:
    used: int
    limit: int
    degraded: bool = False

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


def budget_key(user_id: int) -> str:
    return f"budget:{user_id}:{datetime.now(UTC):%Y%m%d}"


async def check_and_charge(user_id: int | None, tokens: int) -> BudgetState:
    limit = settings.DAILY_TOKEN_BUDGET
    if user_id is None:                     # system jobs are not user-budgeted
        return BudgetState(0, limit)
    r, key = get_redis(), budget_key(user_id)
    try:
        used = int(await r.get(key) or 0)
        if used >= limit:
            from app.observability import BUDGET_REJECTIONS

            BUDGET_REJECTIONS.inc()
            raise BudgetExceeded(BudgetState(used, limit))
        if tokens > 0:
            used = int(await r.incrby(key, tokens))
            await r.expire(key, 2 * 86_400)
    except RedisError as exc:
        log.warning("token budget unavailable, allowing (redis: %s)", exc)
        return BudgetState(0, limit, degraded=True)
    return BudgetState(used, limit)


BUDGET_REPLY = ("You've used today's AI allowance. Course search and your saved "
                "recommendations still work; the advisor will be back tomorrow.")
