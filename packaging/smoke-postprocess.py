#!/usr/bin/env python3
"""Smoke test of the installed post-processing (IND-1250).

Runs the hook exactly as docs/post-record-hook.md configures it,
``["mr-postprocess", "{path}"]``, through meeting_recorder.hooks on a short
synthetic recording, and checks that the event images and the viewer came out.
Uses whatever ``meeting_recorder`` and ``mr-postprocess`` are installed (or on
PYTHONPATH/PATH). No Deepgram key is used: HOME points at an empty folder and
DEEPGRAM_API_KEY is removed, so nothing is sent anywhere.

    python3 packaging/smoke-postprocess.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from meeting_recorder import hooks

TEMPLATE = ["mr-postprocess", "{path}"]


def main() -> int:
    exe = shutil.which("mr-postprocess")
    if not exe:
        print("mr-postprocess not on PATH", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        video = tmp / "Chrome_2026-12-14_10-00-00.mkv"
        # 8 s, one full-screen change at 4 s: one event for mr-extract.
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=white:s=640x400:d=4:r=5",
             "-f", "lavfi", "-i", "color=c=0x202020:s=640x400:d=4:r=5",
             "-filter_complex", "[0][1]concat=n=2:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             str(video)], check=True)
        home = tmp / "home"
        home.mkdir()
        os.environ.pop("DEEPGRAM_API_KEY", None)
        os.environ["HOME"] = str(home)

        proc = hooks.run_post_record_command(TEMPLATE, video)
        if proc is None:
            print("the hook did not start", file=sys.stderr)
            return 1
        code = proc.wait(timeout=300)
        frames = tmp / "frames" / video.stem
        index = frames / "index.json"
        viewer = frames / "visualizador.html"
        print(f"{exe}: exit {code}")
        ok = True
        # 0 = everything done or skipped; 3 = transcription had no key (expected here).
        if code not in (0, 3):
            print(f"FAIL: unexpected exit status {code}", file=sys.stderr)
            ok = False
        if not index.is_file():
            print(f"FAIL: no {index}", file=sys.stderr)
            ok = False
        else:
            data = json.loads(index.read_text())
            events = data if isinstance(data, list) else data.get("events", [])
            print(f"index.json: {len(events)} event(s)")
            if not events:
                print("FAIL: mr-extract found no event in the screen change", file=sys.stderr)
                ok = False
        if not viewer.is_file():
            print(f"FAIL: no {viewer}", file=sys.stderr)
            ok = False
        if video.with_suffix(".json").exists():
            print("FAIL: a transcription was written without a key", file=sys.stderr)
            ok = False
        print("OK" if ok else "FAILED")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
