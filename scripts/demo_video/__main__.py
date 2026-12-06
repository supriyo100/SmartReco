"""python -m scripts.demo_video  — record the story, then stitch MP4 + GIF."""
from __future__ import annotations

import pathlib
import shutil
import sys

from scripts.demo_video.stitch import duration_s, stitch
from scripts.demo_video.story import run

ASSETS = pathlib.Path("docs/assets")
WORK = pathlib.Path(".demo_video_clips")


def main() -> int:
    sys.stdout.reconfigure(errors="replace")       # app CLIs print ✓ on a cp1252 console
    shutil.rmtree(WORK, ignore_errors=True)
    clips = run(WORK)
    mp4, gif = ASSETS / "demo.mp4", ASSETS / "demo.gif"
    stitch(clips, mp4, gif)
    secs = duration_s(mp4)
    mb = gif.stat().st_size / 1e6
    print(f"{mp4}: {secs:.1f}s · {gif}: {mb:.1f} MB · {len(clips)} clips")
    shutil.rmtree(WORK, ignore_errors=True)
    if mb > 8:
        print("warning: GIF over 8 MB; lower gif_width or gif_fps in stitch.py", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
