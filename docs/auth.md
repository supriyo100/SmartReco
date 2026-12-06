# Auth and sessions

![auth flow](assets/auth-flow.svg)

## Tokens — `app/auth/tokens.py`

| | Access | Refresh |
|---|---|---|
| Form | JWT, HS256 | `secrets.token_urlsafe(32)`, opaque |
| Lifetime | 15 min (`ACCESS_TTL_S`) | 7 days (`REFRESH_TTL_S`) |
| Claims / state | `sub`, `role`, `jti`, `fam`, `email`, `exp` | Redis `rt:{sha256}`: user, role, family, `used` |
| Verified by | signature + `exp` + denylist lookup | Redis |

Only the SHA-256 of a refresh token is stored, so a Redis dump yields no usable tokens.

## Rotation and reuse detection

```
rotate(refresh):
    used = HINCRBY rt:{hash} used 1          # atomic, so two racers can't both win
    if family revoked or token unknown:  InvalidToken  → 401
    if used > 1:  revoke_family(family); TokenReuse     → 401
    role = re-read from DB
    issue_tokens(user, role, family=family)          # same family, new pair
```

**Concurrent requests are not theft.** A page navigation and the tracker's
`sendBeacon`, or two open tabs, can spend the same token within milliseconds. A second use
within `REFRESH_RACE_GRACE_S` (10 s) of the first is treated as that race. The losing request
is anonymous for that one response and leaves the cookies alone, and the winner sets the new
ones. Static files and `/api/events` never rotate at all.

A stolen refresh token can be used once. The next time either party presents it, the server
sees a used token, and every token in that family is revoked. Re-reading the role on each
rotation means a demotion takes effect within one access lifetime (15 minutes), without a DB
lookup on every request.

## Logout

`deny_access(jti, until=exp)` stops the current access token immediately.
`revoke_family(family)` kills every refresh token of the session. Then the cookies are cleared.

## Browser and API

- **Browser.** `access`, `refresh`, `sid` and `csrf` cookies. The token cookies are
  `httpOnly`, `SameSite=Lax`, and `Secure` on HTTPS. When the access cookie has expired,
  `identity_middleware` rotates it on the next request without the user noticing.
- **CSRF.** Double submit. `verify_csrf` compares the `csrf` cookie with the `X-CSRF-Token`
  header or the `csrf_token` form field. Every POST form carries the hidden field, and
  `chat.js` sends the header. Bearer-authenticated requests skip the check, since they carry
  no ambient credentials.
- **API.** `POST /auth/token` (JSON credentials → token pair) and `POST /auth/refresh`. Send
  `Authorization: Bearer <access>`.

## Dependencies — `app/auth/deps.py`

```python
@router.get("/admin/approvals", dependencies=[Depends(require_admin)])
@router.post("/chat", dependencies=[Depends(rate_limit("chat", 20, 60))])
async def handler(user: Principal = Depends(get_current_user), db = Depends(get_db)): ...
```

`rate_limit` is a fixed-window counter (`INCR` + `EXPIRE`) keyed per user, or per IP for
anonymous callers. It answers `429` with `Retry-After`. Login is limited to 10 per minute and
chat to 20 per minute.

## When Redis is down

| Operation | Behaviour | Why |
|---|---|---|
| login, refresh | **fail closed** (503) | never issue credentials that cannot be revoked |
| denylist check | fail open | a 15-minute token is bounded anyway |
| rate limits, budget | fail open | availability over metering |
| scheduler locks | fail closed (skip the run) | a duplicate email cannot be recalled |

Outside `ENV=development`/`test`, the app refuses to start while `JWT_SECRET` or `SECRET_KEY`
is still a public default (`app.config.insecure_secrets`).

Passwords are hashed with bcrypt. An admin is created with
`python -m app.auth.cli create-admin you@example.com`.
