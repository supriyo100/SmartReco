# Demo video

`make demo-video` (`python -m scripts.demo_video`) records the README demo. It writes
`docs/assets/demo.mp4` (H.264) and `docs/assets/demo.gif` (12 fps, 960 px, under 8 MB).

## What it needs

- The app on `APP_URL` (default `http://localhost:8000`) with a seeded catalog: `make up-obs`
  then `make seed`, or `make dev` against `make infra`.
- Jaeger on `JAEGER_URL` for the tracing scene. Langfuse on `LANGFUSE_URL` for the LLM-tracing
  scene. A service that is not running is replaced by a card that says so. Nothing is faked.
- `PRIMARY_API_KEY` set in the app, if you want LLM-written explanations and chat answers.
  Without it, the video shows the template path.
- Chromium for Playwright (`python -m playwright install chromium`).

The script creates a demo admin (`DEMO_ADMIN_EMAIL` / `DEMO_ADMIN_PASSWORD`) and, after the
learner signs up, one held re-engagement email. Both go through the app's own code
(`create_admin`, `approvals.enqueue`).

## Files

| File | Role |
|---|---|
| `story.py` | the scenes: sign up → browse → recommendations → chat → approval → Jaeger → Langfuse → eval → end. Each scene is a Playwright page, so each scene is one clip. |
| `cards.py` | title cards (HTML), including the eval table read from `evals/results/latest.json` |
| `stitch.py` | ffmpeg from the `imageio-ffmpeg` wheel: re-encodes each clip, concatenates them into MP4, then makes a palette GIF |
