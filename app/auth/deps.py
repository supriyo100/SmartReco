"""Request-scoped identity: the middleware and the FastAPI dependencies.

    identity_middleware   decodes the access JWT (Bearer header or cookie) into
                          request.state.principal, with no DB lookup; on an
                          expired access cookie with a valid refresh cookie it
                          rotates and sets the new cookies on the response
    get_current_user      Principal, or 401
    optional_user         Principal | None
    require_role(*roles)  Principal with one of `roles`, or 403
    current_user          the User row (for handlers that need it), or None
    require_user          the User row, or 401
    rate_limit(...)       fixed-window counter in Redis, 429 + Retry-After
    verify_csrf           double-submit check on unsafe cookie-authenticated requests

Redis failure policy: minting credentials (login, refresh rotation) fails
closed; the denylist check and rate limiting fail open with a warning. The
denylist only shortens a token that expires within ACCESS_TTL_S anyway, and a
rate limiter that takes the site down with it protects nothing.
"""
from __future__ import annotations

import hmac
import logging
import secrets
import time
import uuid

from redis.exceptions import RedisError
from sqlalchemy import select

from app.auth.security import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    REFRESH_COOKIE,
    SID_COOKIE,
    clear_auth_cookies,
    cookie_kwargs,
    set_auth_cookies,
)
from app.auth.tokens import InvalidToken, Principal, TokenRace, decode_access, is_denied, rotate
from app.cache import get_redis
from app.db.models import User
from app.db.session import session_scope
from fastapi import Depends, HTTPException, Request, status

log = logging.getLogger("auth")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def _may_rotate(path: str) -> bool:
    """Static files and telemetry beacons never spend a refresh token: they fire
    alongside page navigations, and racing them for the rotation is pointless."""
    return not (path.startswith("/static/") or path == "/api/events")


async def _verify(token: str | None) -> Principal | None:
    if not token:
        return None
    try:
        principal = decode_access(token)
    except InvalidToken:
        return None
    try:
        if await is_denied(principal.jti):
            return None
    except RedisError as exc:
        log.warning("denylist check skipped, redis unavailable: %s", exc)
    return principal


async def identity_middleware(request: Request, call_next):
    """Populate request.state.{principal,user_id,role,email,session_id,csrf}."""
    principal: Principal | None = None
    new_pair: tuple[str, str] | None = None
    clear = False

    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        request.state.auth_scheme = "bearer"
        principal = await _verify(auth[7:].strip())
    else:
        request.state.auth_scheme = "cookie"
        principal = await _verify(request.cookies.get(ACCESS_COOKIE))
        refresh = request.cookies.get(REFRESH_COOKIE)
        if principal is None and refresh and _may_rotate(request.url.path):
            try:
                access, refresh_new, principal = await rotate(refresh)
                new_pair = (access, refresh_new)
            except TokenRace:                  # the concurrent winner sets cookies
                pass
            except InvalidToken:
                clear = True
            except RedisError as exc:          # fail closed: stay anonymous
                log.warning("refresh rotation unavailable, redis down: %s", exc)

    request.state.principal = principal
    request.state.user_id = principal.user_id if principal else None
    request.state.role = principal.role if principal else None
    request.state.email = principal.email if principal else None

    # Anonymous visitors get a persistent `sid` so their events can be stitched
    # to a user_id at login (§4.2).
    sid = request.cookies.get(SID_COOKIE)
    new_sid = None
    if not sid:
        sid = new_sid = uuid.uuid4().hex
    request.state.session_id = sid

    csrf = request.cookies.get(CSRF_COOKIE)
    new_csrf = None
    if not csrf:
        csrf = new_csrf = secrets.token_urlsafe(32)
    request.state.csrf = csrf

    response = await call_next(request)

    handler_set = " ".join(response.headers.getlist("set-cookie"))
    if new_pair and f"{ACCESS_COOKIE}=" not in handler_set:
        set_auth_cookies(response, request, *new_pair)
    elif clear and f"{ACCESS_COOKIE}=" not in handler_set:
        clear_auth_cookies(response)
    readable = {**cookie_kwargs(request), "httponly": False}
    if new_sid:
        response.set_cookie(SID_COOKIE, new_sid, **readable)
    if new_csrf:
        response.set_cookie(CSRF_COOKIE, new_csrf, **readable)
    return response


async def optional_user(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)


async def get_current_user(principal: Principal | None = Depends(optional_user)) -> Principal:
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login required",
                            headers={"WWW-Authenticate": "Bearer"})
    return principal


def require_role(*roles: str):
    async def _dep(principal: Principal = Depends(get_current_user)) -> Principal:
        if principal.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role: {', '.join(roles)}")
        return principal
    return _dep


require_admin = require_role("admin")


async def current_user(principal: Principal | None = Depends(optional_user)) -> User | None:
    """The User row, for handlers that need more than the token carries."""
    if principal is None:
        return None
    async with session_scope() as s:
        return (await s.execute(select(User).where(User.id == principal.user_id))).scalar_one_or_none()


async def require_user(user: User | None = Depends(current_user)) -> User:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login required",
                            headers={"WWW-Authenticate": "Bearer"})
    return user


def rate_limit(name: str, limit: int, window_s: int):
    """Fixed window per user (or client IP when anonymous): rl:{name}:{who}:{window}."""
    async def _dep(request: Request) -> None:
        principal = getattr(request.state, "principal", None)
        who = str(principal.user_id) if principal else (request.client.host if request.client else "anon")
        now = time.time()
        key = f"rl:{name}:{who}:{int(now // window_s)}"
        r = get_redis()
        try:
            count = await r.incr(key)
            if count == 1:
                await r.expire(key, window_s)
        except RedisError as exc:
            log.warning("rate limit %r skipped, redis unavailable: %s", name, exc)
            return
        if count > limit:
            retry = max(1, window_s - int(now) % window_s)
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "rate limit exceeded",
                                headers={"Retry-After": str(retry)})
    return _dep


async def verify_csrf(request: Request) -> None:
    """Double-submit: the `csrf` cookie must match the X-CSRF-Token header or the
    `csrf_token` form field. Bearer requests are exempt — a browser never
    attaches an Authorization header cross-site on its own."""
    if request.method in SAFE_METHODS or getattr(request.state, "auth_scheme", "") == "bearer":
        return
    cookie = request.cookies.get(CSRF_COOKIE, "")
    sent = request.headers.get("x-csrf-token", "")
    ctype = request.headers.get("content-type", "")
    if not sent and ("form" in ctype):
        sent = str((await request.form()).get("csrf_token") or "")
    if not cookie or not sent or not hmac.compare_digest(cookie, sent):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
