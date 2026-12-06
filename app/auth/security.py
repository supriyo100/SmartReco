"""Password hashing and the auth cookies.

bcrypt for passwords. Sessions are JWT access tokens plus rotating refresh
tokens (app/auth/tokens.py), carried in three cookies:

    access   httpOnly, SameSite=Lax, 15 min    the JWT
    refresh  httpOnly, SameSite=Lax, 7 days    opaque, rotated on every use
    csrf     readable, SameSite=Lax            double-submit token for forms/fetch

API clients send `Authorization: Bearer <access>` instead and skip cookies and
CSRF entirely.
"""
from __future__ import annotations

import bcrypt

from app.config import settings

ACCESS_COOKIE = "access"
REFRESH_COOKIE = "refresh"
CSRF_COOKIE = "csrf"
SID_COOKIE = "sid"
MAX_AGE_S = 60 * 60 * 24 * 14  # 14 days (anonymous sid)
MAX_PW_BYTES = 72              # bcrypt's hard limit


# bcrypt directly, not passlib: passlib 1.7.4 is unmaintained and its bcrypt
# backend breaks against bcrypt >= 4.1 (reads bcrypt.__about__, which is gone,
# then hands hashpw an over-length config that bcrypt 5 rejects outright).
# The API we need here is two function calls.
def hash_password(raw: str) -> str:
    # bcrypt truncates past 72 bytes; refuse rather than silently accept a
    # password whose tail does nothing.
    pw = raw.encode("utf-8")
    if len(pw) > MAX_PW_BYTES:
        raise ValueError(f"password too long (max {MAX_PW_BYTES} bytes)")
    return bcrypt.hashpw(pw, bcrypt.gensalt()).decode("ascii")


def verify_password(raw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(raw.encode("utf-8"), hashed.encode("ascii"))
    except (ValueError, TypeError):
        # Malformed stored hash, or an over-length candidate — not a match,
        # and not a 500.
        return False


def cookie_kwargs(request=None, max_age: int = MAX_AGE_S) -> dict:
    """Shared cookie flags.

    `secure` is decided by the request scheme, not the env name. Keying it off
    ENV alone means any non-development deployment served over plain http sets
    Secure cookies the browser then refuses to send back — login appears to
    succeed and every subsequent request is anonymous. Falling back to
    `ENV != development` only when there is no request to inspect.
    """
    if request is not None:
        # url.scheme already reflects X-Forwarded-Proto when uvicorn runs with
        # --proxy-headers, which is the usual TLS-terminating-proxy setup.
        secure = request.url.scheme == "https"
    else:
        secure = settings.ENV not in ("development", "test")
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": secure,
        "max_age": max_age,
        "path": "/",
    }


def set_auth_cookies(response, request, access: str, refresh: str) -> None:
    response.set_cookie(ACCESS_COOKIE, access, **cookie_kwargs(request, settings.ACCESS_TTL_S))
    response.set_cookie(REFRESH_COOKIE, refresh, **cookie_kwargs(request, settings.REFRESH_TTL_S))


def clear_auth_cookies(response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/")
