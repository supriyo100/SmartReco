"""Join the recorded .webm clips into docs/assets/demo.mp4 and demo.gif.

Uses the ffmpeg binary that ships with the `imageio-ffmpeg` wheel, so nothing
has to be installed system-wide.
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import tempfile

import imageio_ffmpeg

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def _run(*args: str) -> str:
    proc = subprocess.run([FFMPEG, "-hide_banner", "-y", *args],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-2000:])
    return proc.stderr


def duration_s(path: pathlib.Path) -> float:
    """Container duration via `ffmpeg -i` (the wheel has no ffprobe)."""
    proc = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True, check=False)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", proc.stderr)
    if not m:
        raise RuntimeError(f"no duration for {path}")
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


def stitch(clips: list[pathlib.Path], mp4: pathlib.Path, gif: pathlib.Path,
           *, gif_width: int = 960, gif_fps: int = 12) -> None:
    mp4.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmpd = pathlib.Path(tmp)
        # Re-encode each clip to identical H.264 first: Playwright's VP8 webm
        # clips have variable timestamps that the concat demuxer mishandles.
        parts = []
        for i, clip in enumerate(clips):
            part = tmpd / f"{i:02d}.mp4"
            _run("-i", str(clip), "-vf", "fps=30,scale=1280:720,format=yuv420p",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-an", str(part))
            parts.append(part)
        listing = tmpd / "list.txt"
        listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        _run("-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
             "-movflags", "+faststart", str(mp4))

    palette_filter = (f"fps={gif_fps},scale={gif_width}:-1:flags=lanczos,split[a][b];"
                      f"[a]palettegen=max_colors=128:stats_mode=diff[p];"
                      f"[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle")
    _run("-i", str(mp4), "-filter_complex", palette_filter, str(gif))
