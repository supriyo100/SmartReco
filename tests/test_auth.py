"""Auth: JWT access tokens, rotating refresh-token families, RBAC, CSRF, rate limits.

Failure policy under test: the session store (Redis) being down must fail
CLOSED for anything that mints credentials (login, refresh) and OPEN for rate
limiting, which only protects capacity.
"""
from __future__ import annotations

import logging
import time
import uuid

import jwt
import pytest
import redis.exceptions

from tests._http import http_client

PW = "hunter2hunter2"


@pytest.fixture
async def client():
    async with http_client() as c:
        yield c


@pytest.fixture
def broken_redis(monkeypatch):
    """A Redis whose every call fails the way a dead server does."""
    import app.cache as cache

    class _Down:
        def __getattr__(self, name):
            def _fail(*_a, **_k):
                raise redis.exceptions.ConnectionError("redis is down")
            return _fail

    def _break():
        monkeypatch.setattr(cache, "_client", _Down())
    return _break


async def _register(c) -> str:
    email = f"a_{uuid.uuid4().hex[:10]}@example.com"
    r = await c.post("/auth/register", data={"email": email, "password": PW})
    assert r.status_code == 303, r.text
    return email


async def _tokens(c, email: str) -> dict:
    r = await c.post("/auth/token", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()


def _set_cookies(r) -> dict[str, str]:
    out = {}
    for line in r.headers.get_list("set-cookie"):
        name, _, rest = line.partition("=")
        out[name.strip()] = rest
    return out


async def test_login_sets_access_and_refresh_cookies(client):
    email = await _register(client)
    async with http_client() as fresh:
        r = await fresh.post("/auth/login", data={"email": email, "password": PW})
    assert r.status_code == 303
    cookies = _set_cookies(r)
    assert "access" in cookies and "refresh" in cookies
    assert "httponly" in cookies["access"].lower()
    assert "httponly" in cookies["refresh"].lower()
    assert "samesite=lax" in cookies["refresh"].lower()


async def test_refresh_rotates_and_old_token_reuse_revokes_family(client):
    email = await _register(client)
    first = await _tokens(client, email)

    r2 = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert r2.status_code == 200
    second = r2.json()
    assert second["refresh_token"] != first["refresh_token"]

    # Replaying the already-used token is theft evidence: refused...
    bad = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert bad.status_code == 401
    # ...and the whole family dies with it, including the legitimate successor.
    again = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert again.status_code == 401


async def test_logout_denylists_access_token(client):
    email = await _register(client)
    tok = await _tokens(client, email)
    bearer = {"Authorization": f"Bearer {tok['access_token']}"}
    async with http_client() as api:
        assert (await api.get("/api/chat/history", headers=bearer)).status_code == 200
        assert (await api.post("/auth/logout", headers=bearer)).status_code == 303
        assert (await api.get("/api/chat/history", headers=bearer)).status_code == 401
        # Logout also revoked the refresh family.
        r = await api.post("/auth/refresh", json={"refresh_token": tok["refresh_token"]})
        assert r.status_code == 401


async def test_bearer_header_works_for_api(client):
    email = await _register(client)
    tok = await _tokens(client, email)
    async with http_client(csrf=False) as api:     # no cookies, no CSRF token
        api.cookies.clear()
        r = await api.post("/api/chat", json={"message": "hello"},
                           headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert r.status_code == 200


async def test_bad_bearer_is_401(client):
    r = await client.get("/api/chat/history", headers={"Authorization": "Bearer not.a.jwt"})
    assert r.status_code == 401


async def test_require_role_admin_forbids_user(client):
    await _register(client)
    assert (await client.get("/admin")).status_code == 403


async def test_expired_access_refreshes_transparently(client):
    from app.auth.tokens import encode_access

    await _register(client)
    claims = jwt.decode(client.cookies.get("access"), options={"verify_signature": False})
    expired, _ = encode_access(int(claims["sub"]), claims["role"], claims["fam"],
                               email=claims.get("email", ""), ttl=-60)
    refresh, csrf = client.cookies.get("refresh"), client.cookies.get("csrf")
    client.cookies.clear()
    client.cookies.set("access", expired)
    client.cookies.set("refresh", refresh)
    client.cookies.set("csrf", csrf)

    r = await client.get("/profile")
    assert r.status_code == 200
    assert "access" in _set_cookies(r) and "refresh" in _set_cookies(r)


async def test_post_form_without_csrf_rejected():
    async with http_client(csrf=False) as c:
        r = await c.post("/auth/login", data={"email": "x@example.com", "password": PW})
    assert r.status_code == 403


async def test_rate_limit_returns_429(client, redis):
    await _register(client)
    claims = jwt.decode(client.cookies.get("access"), options={"verify_signature": False})
    window = int(time.time() // 60)
    await redis.set(f"rl:chat:{claims['sub']}:{window}", 19)

    assert (await client.post("/api/chat", json={"message": "hello"})).status_code == 200
    r = await client.post("/api/chat", json={"message": "hello again"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1


async def test_ratelimit_fails_open_when_redis_down(client, broken_redis, caplog):
    email = await _register(client)
    tok = await _tokens(client, email)
    broken_redis()
    with caplog.at_level(logging.WARNING):
        r = await client.post("/api/chat", json={"message": "hello"},
                              headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert r.status_code == 200
    assert any("rate limit" in rec.getMessage() for rec in caplog.records)


async def test_login_fails_closed_when_redis_down(client, broken_redis):
    email = await _register(client)
    broken_redis()
    assert (await client.post("/auth/token",
                              json={"email": email, "password": PW})).status_code == 503
    r = await client.post("/auth/login", data={"email": email, "password": PW})
    assert r.status_code == 503
