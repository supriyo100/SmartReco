"""The scripted demo: Playwright drives the running app, one clip per scene.

Assumes the app is serving on APP_URL with a seeded catalog (`make up-obs` or
`make up-full`, then `make seed`). Scenes whose service is not running (Jaeger,
Langfuse) are replaced by a card that says how to see them; nothing is faked.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import pathlib
import time
import urllib.parse
import urllib.request

from playwright.sync_api import Page, sync_playwright

from scripts.demo_video import cards

APP = os.environ.get("APP_URL", "http://localhost:8000")
JAEGER = os.environ.get("JAEGER_URL", "http://localhost:16686")
LANGFUSE = os.environ.get("LANGFUSE_URL", "http://localhost:3000")
REPO = os.environ.get("DEMO_REPO_URL", "github.com/supriyo100/SmartReco")
ADMIN_EMAIL = os.environ.get("DEMO_ADMIN_EMAIL", "demo-admin@smartreco.local")
ADMIN_PASSWORD = os.environ.get("DEMO_ADMIN_PASSWORD", "demo-admin-pass")
VIEWPORT = {"width": 1280, "height": 720}
BROWSE = [
    "retrieval-augmented-generation-from-scratch-foundations",
    "securing-llm-applications-essentials",
    "llm-observability-with-opentelemetry-and-langfuse-foundations",
    "evaluating-llm-applications-for-beginners",
]
QUESTION = "I build LLM apps at work. What should I learn to ship them safely to production?"


def _reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3):
            return True
    except Exception:
        return False


def _db_prepare(learner_email: str | None) -> None:
    """Admin account, and (once the learner exists) one held re-engagement email."""
    os.environ.setdefault("DATABASE_URL",
                          "postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco")
    saved = asyncio.get_event_loop_policy()        # Playwright needs Windows' Proactor loop
    from app.db.session import use_psycopg_compatible_loop

    use_psycopg_compatible_loop()                  # ...and psycopg needs a selector loop

    async def go() -> None:
        from sqlalchemy import select

        from app.approvals.service import enqueue
        from app.auth.cli import create_admin
        from app.db.models import User
        from app.db.session import session_scope

        if learner_email is None:
            await create_admin(ADMIN_EMAIL, ADMIN_PASSWORD)   # no-op if it exists
            return
        async with session_scope() as s:
            uid = (await s.execute(select(User.id).where(User.email == learner_email))).scalar_one()
            await enqueue(s, "reengage_email", {"user_id": uid, "reason": "demo: inactive 14 days"})
            await s.commit()

    try:
        # A thread of its own: sync_playwright already runs a loop on this one.
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            pool.submit(asyncio.run, go()).result()
    finally:
        asyncio.set_event_loop_policy(saved)


class Recorder:
    """One browser context per actor; every scene is a fresh page = one clip."""

    def __init__(self, pw, out: pathlib.Path):
        self.browser = pw.chromium.launch()
        self.out = out
        self.clips: list[pathlib.Path] = []
        self.contexts: dict[str, object] = {}

    def ctx(self, actor: str):
        if actor not in self.contexts:
            self.contexts[actor] = self.browser.new_context(
                viewport=VIEWPORT, record_video_dir=str(self.out),
                record_video_size=VIEWPORT)
        return self.contexts[actor]

    def scene(self, actor: str, fn) -> None:
        page = self.ctx(actor).new_page()
        try:
            fn(page)
        finally:
            video = page.video
            page.close()
            if video:
                self.clips.append(pathlib.Path(video.path()))

    def card(self, html: str, seconds: float = 3.0) -> None:
        def show(page: Page) -> None:
            page.set_content(html)
            page.wait_for_timeout(int(seconds * 1000))
        self.scene("cards", show)

    def close(self) -> None:
        for c in self.contexts.values():
            c.close()
        self.browser.close()


def run(out: pathlib.Path) -> list[pathlib.Path]:
    out.mkdir(parents=True, exist_ok=True)
    _db_prepare(None)
    learner = f"learner{int(time.time())}@example.com"

    with sync_playwright() as pw:
        r = Recorder(pw, out)

        # 1 — title
        r.card(cards.card("SmartReco", "AI course recommendations, built like production",
                          "Behaviour-driven recommendations · hybrid RAG + cross-encoder · "
                          "a harnessed agent · traced end to end", "ai"), 4)

        # 2 — sign up (JWT access + rotating refresh cookies)
        r.card(cards.card("1 · Auth", "Sign up",
                          "15-minute JWT + rotating refresh token families in Redis, CSRF on every form."))

        def signup(page: Page) -> None:
            page.goto(f"{APP}/auth/register")
            page.fill("input[name=email]", learner)
            page.fill("input[name=password]", "learner-pass-123")
            page.locator("input[name=full_name]").press_sequentially("Asha Rao", delay=40)
            page.locator("input[name=target_role]").press_sequentially("ML Engineer", delay=40)
            page.wait_for_timeout(600)
            page.click("button[type=submit]")
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(1500)
        r.scene("learner", signup)

        # 3 — browse (behaviour events)
        r.card(cards.card("2 · Behaviour", "Browse a few courses",
                          "tracker.js batches views and dwell time to /api/events; the planner decides "
                          "whether anything changed enough to call a model.", "data"))

        def browse(page: Page) -> None:
            for slug in BROWSE:
                page.goto(f"{APP}/course/{slug}")
                page.wait_for_timeout(1200)
                page.mouse.wheel(0, 500)
                page.wait_for_timeout(1400)
            page.goto(f"{APP}/")                    # pagehide flushes the last dwell
            page.wait_for_timeout(1500)
        r.scene("learner", browse)

        # 4 — recommendations
        r.card(cards.card("3 · Recommendations", "Recommendations appear",
                          "Hybrid retrieval → behaviour + relevance ranking → explanation "
                          "(LLM, or a template with no key) → every id validated.", "ai"))

        def recs(page: Page) -> None:
            page.goto(f"{APP}/recommendations")
            page.wait_for_timeout(2500)
            page.reload()
            page.wait_for_timeout(1500)
            page.mouse.wheel(0, 450)
            page.wait_for_timeout(2500)
        r.scene("learner", recs)

        # 5 — chat
        r.card(cards.card("4 · Agent", "Ask the advisor",
                          "Guardrails → budget → hybrid search + cross-encoder → tool-calling agent → "
                          "output grounding: it can only name courses it retrieved.", "ai"))

        def chat(page: Page) -> None:
            page.goto(f"{APP}/")
            page.wait_for_timeout(800)
            page.click("#chat-open")
            page.wait_for_timeout(600)
            page.locator("#chat-input").press_sequentially(QUESTION, delay=25)
            page.click("#chat-send")
            page.wait_for_timeout(700)                # let chat.js disable the button first
            page.wait_for_function(
                "() => { const s = document.getElementById('chat-send'); return s && !s.disabled; }",
                timeout=90_000)
            page.wait_for_timeout(1500)
            page.locator("#chat-log").evaluate("el => el.scrollTop = el.scrollHeight")
            page.wait_for_timeout(4500)
        r.scene("learner", chat)

        # 6 — human approval
        _db_prepare(learner)
        r.card(cards.card("5 · Human approval", "An admin approves a held email",
                          "Re-engagement mail waits in pending_approvals until an admin decides; "
                          "on approval it re-checks eligibility, so a learner who came back is skipped.",
                          "app"))

        def approve(page: Page) -> None:
            page.goto(f"{APP}/auth/login")
            page.fill("input[name=email]", ADMIN_EMAIL)
            page.fill("input[name=password]", ADMIN_PASSWORD)
            page.click("button[type=submit]")
            page.wait_for_load_state("networkidle")
            page.goto(f"{APP}/admin/approvals")
            page.wait_for_timeout(2000)
            page.locator("form[action$='/approve'] button").first.click()
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(2500)
        r.scene("admin", approve)

        # 7 — Jaeger
        r.card(cards.card("6 · Tracing", "The same chat turn in Jaeger",
                          "FastAPI, SQL, Redis and outbound LLM calls as one trace.", "obs"))
        trace_id = _latest_trace("POST /api/chat")
        if trace_id:
            def jaeger(page: Page) -> None:
                page.goto(f"{JAEGER}/trace/{trace_id}")
                page.wait_for_timeout(3000)
                page.mouse.wheel(0, 400)
                page.wait_for_timeout(3000)
            r.scene("cards", jaeger)
        else:
            r.card(cards.card("Jaeger", "Not running in this recording",
                              "make up-obs → http://localhost:16686", "obs"))

        # 8 — Langfuse
        if _reachable(f"{LANGFUSE}/api/public/health"):
            def langfuse(page: Page) -> None:
                page.goto(f"{LANGFUSE}/auth/sign-in")
                page.fill("input[type=email]", "admin@smartreco.local")
                page.fill("input[type=password]", "smartreco-admin")
                page.keyboard.press("Enter")
                page.wait_for_timeout(3000)
                page.goto(f"{LANGFUSE}/project/smartreco/traces")
                page.wait_for_timeout(4000)
            r.card(cards.card("7 · LLM tracing", "Langfuse: generations, prompts, cost", "", "ai"))
            r.scene("cards", langfuse)
        else:
            r.card(cards.card("7 · LLM tracing", "Langfuse (self-hosted)",
                              "Generations with prompt name@version, tokens and cost; eval scores. "
                              "Opt-in: make up-full → http://localhost:3000", "ai"), 4)

        # 9 — evaluation
        doc = json.loads(pathlib.Path("evals/results/latest.json").read_text(encoding="utf-8"))
        r.card(cards.eval_card(doc), 7)

        # 10 — end
        r.card(cards.card("SmartReco", REPO,
                          "make up · make eval · README has the architecture, the numbers "
                          "and the trade-offs.", "app"), 4)
        clips = list(r.clips)
        r.close()
    return clips


def _latest_trace(operation: str) -> str | None:
    q = urllib.parse.urlencode({"service": "smartreco", "operation": operation, "limit": 1})
    try:
        time.sleep(3)                                     # let the batch exporter flush
        with urllib.request.urlopen(f"{JAEGER}/api/traces?{q}", timeout=5) as resp:
            data = json.load(resp).get("data") or []
        return data[0]["traceID"] if data else None
    except Exception:
        return None
