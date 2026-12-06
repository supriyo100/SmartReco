"""Test HTTP client that behaves like the browser UI does for CSRF.

The app uses double-submit CSRF: a readable `csrf` cookie whose value must come
back on every unsafe request (form field or `X-CSRF-Token` header). chat.js
sends the header; this client does the same, so tests exercise the real check
instead of bypassing it.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


@asynccontextmanager
async def http_client(*, csrf: bool = True):
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        if csrf:
            async def _attach(request):
                token = c.cookies.get("csrf")
                if token and request.method in UNSAFE:
                    request.headers["X-CSRF-Token"] = token

            c.event_hooks["request"].append(_attach)
        await c.get("/healthz")            # receive the sid + csrf cookies
        yield c
