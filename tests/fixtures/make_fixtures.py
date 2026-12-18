#!/usr/bin/env python3
"""Regenerate the committed media fixtures in this directory.

The fixtures are real, decodable files produced by FFmpeg from synthetic
FFmpeg sources (lavfi test pattern + sine tone). They are *test inputs only*;
they are never used as creative assets by the editing workflow.

Normal test runs do NOT need FFmpeg: the generated files are committed.
Run this script only if you need to regenerate them:

    python tests/fixtures/make_fixtures.py [--ffmpeg PATH]

Outputs (all 72x128, 30 fps, 1.0 s):
    tiny_av.mp4          H.264 + AAC (moov at end, i.e. NOT faststart, so a
                         truncated copy genuinely fails ffprobe)
    tiny_video_only.mp4  H.264, no audio track
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

GLOBAL = ["-hide_banner", "-loglevel", "error", "-y"]
# Output options: must come AFTER the inputs, before the output filename.
OUTPUT_OPTS = ["-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
               "-map_metadata", "-1"]
VIDEO_SRC = ["-f", "lavfi", "-i", "testsrc=size=72x128:rate=30:duration=1"]
AUDIO_SRC = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1"]
VCODEC = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-g", "30"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    args = ap.parse_args()
    if not args.ffmpeg:
        print("ffmpeg not found; pass --ffmpeg PATH", file=sys.stderr)
        return 2
    jobs = {
        "tiny_av.mp4": VIDEO_SRC + AUDIO_SRC + VCODEC + ["-c:a", "aac", "-b:a", "32k", "-shortest"],
        "tiny_video_only.mp4": VIDEO_SRC + VCODEC + ["-an"],
    }
    for name, spec in jobs.items():
        out = HERE / name
        subprocess.run([args.ffmpeg, *GLOBAL, *spec, *OUTPUT_OPTS, str(out)], check=True)
        print(f"wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
