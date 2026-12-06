"""JWT access tokens and rotating refresh-token families.

    access   JWT (HS256), 15 min, stateless: sub, role, email, fam, jti, exp.
             Verified without a DB or Redis round-trip, except the denylist
             check that makes logout immediate.
    refresh  opaque random string, 7 days, stored in Redis by its SHA-256:
                 rt:{hash}      -> {family, user_id, used}    TTL = refresh TTL
                 rtfam:{family} -> "revoked"
             Every use rotates it: the old token is marked used and a new one
             is issued in the same family.

Reuse detection. A refresh token is used once. If a used token shows up again,
either the legitimate client or a thief is replaying it, and the server cannot
tell which, so the whole family is revoked and both must log in again. This is
the OAuth 2.0 Security BCP's rotation scheme; `HINCRBY used 1` makes the
"first use wins" check atomic without a Lua script.
"""
from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass

import jwt

from app.cache import get_redis
from app.config import settings

ALGORITHM = "HS256"


class InvalidToken(Exception):
    """Unknown, expired, malformed or revoked."""


# Two requests carrying the same expired session (a page navigation and the
# tracker's sendBeacon, or two tabs) legitimately spend one refresh token twice
# within milliseconds. A replay inside this window is treated as that race, not
# as theft; later replays still revoke the family.
REFRESH_RACE_GRACE_S = 10


class TokenRace(InvalidToken):
    """Lost a concurrent rotation of the same token. Not theft: stay anonymous
    for this request and leave the cookies alone; the winner sets new ones."""


class TokenReuse(InvalidToken):
    """A rotated refresh token was presented again; its family is now revoked."""


@dataclass(frozen=True)
class Principal:
    user_id: int
    role: str
    jti: str
    family: str = ""
    email: str = ""
    exp: int = 0


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def encode_access(user_id: int, role: str, family: str, *, email: str = "",
                  ttl: int | None = None) -> tuple[str, str]:
    now = int(time.time())
    jti = uuid.uuid4().hex
    claims = {"sub": str(user_id), "role": role, "email": email, "fam": family,
              "jti": jti, "iat": now, "exp": now + (settings.ACCESS_TTL_S if ttl is None else ttl),
              "typ": "access"}
    return jwt.encode(claims, settings.JWT_SECRET, algorithm=ALGORITHM), jti


def decode_access(token: str) -> Principal:
    """Signature and expiry only. The denylist is checked by the caller."""
    try:
        c = jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGORITHM],
                       options={"require": ["sub", "exp", "jti"]})
    except jwt.PyJWTError as exc:
        raise InvalidToken(str(exc)) from exc
    if c.get("typ") != "access":
        raise InvalidToken("not an access token")
    return Principal(user_id=int(c["sub"]), role=c.get("role", "user"), jti=c["jti"],
                     family=c.get("fam", ""), email=c.get("email", ""), exp=int(c["exp"]))


async def _new_refresh(user_id: int, family: str) -> str:
    token = secrets.token_urlsafe(32)
    key = f"rt:{_hash(token)}"
    r = get_redis()
    await r.hset(key, mapping={"family": family, "user_id": str(user_id), "used": "0"})
    await r.expire(key, settings.REFRESH_TTL_S)
    return token


async def issue_tokens(user_id: int, role: str, *, email: str = "",
                       family: str | None = None) -> tuple[str, str]:
    """A new (access, refresh) pair. A new login starts a new family."""
    family = family or uuid.uuid4().hex
    refresh = await _new_refresh(user_id, family)
    access, _ = encode_access(user_id, role, family, email=email)
    return access, refresh


async def rotate(refresh: str) -> tuple[str, str, Principal]:
    """Spend a refresh token for a new pair in the same family.

    Role and email are re-read from the database here, so a role change or a
    deleted account takes effect at the next rotation (at most ACCESS_TTL_S).
    """
    from sqlalchemy import select

    from app.db.models import User
    from app.db.session import session_scope

    r = get_redis()
    key = f"rt:{_hash(refresh or '')}"
    row = await r.hgetall(key)
    if not row:
        raise InvalidToken("unknown refresh token")
    family = row["family"]
    if await r.exists(f"rtfam:{family}"):
        raise InvalidToken("refresh family revoked")
    if await r.hincrby(key, "used", 1) > 1:
        first_use = await r.hget(key, "used_at")
        if first_use is None or time.time() - float(first_use) < REFRESH_RACE_GRACE_S:
            raise TokenRace("concurrent rotation of the same refresh token")
        await revoke_family(family)
        raise TokenReuse("refresh token reused")
    await r.hset(key, "used_at", str(time.time()))

    async with session_scope() as s:
        user = (await s.execute(
            select(User.id, User.role, User.email, User.is_active)
            .where(User.id == int(row["user_id"])))).first()
    if user is None or not user.is_active:
        await revoke_family(family)
        raise InvalidToken("account no longer active")

    access, refresh_new = await issue_tokens(user.id, user.role, email=user.email, family=family)
    return access, refresh_new, decode_access(access)


async def revoke_family(family: str) -> None:
    if family:
        await get_redis().set(f"rtfam:{family}", "revoked", ex=settings.REFRESH_TTL_S)


async def revoke_refresh(refresh: str) -> None:
    """Revoke the family a refresh token belongs to (logout with only a cookie)."""
    row = await get_redis().hgetall(f"rt:{_hash(refresh or '')}")
    if row:
        await revoke_family(row["family"])


async def deny_access(jti: str, ttl: int) -> None:
    """Make one access token unusable before it expires (logout)."""
    if jti and ttl > 0:
        await get_redis().set(f"deny:{jti}", "1", ex=ttl)


async def is_denied(jti: str) -> bool:
    return bool(await get_redis().exists(f"deny:{jti}"))
