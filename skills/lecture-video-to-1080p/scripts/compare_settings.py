#!/usr/bin/env python3
"""Try size settings on samples spread over the video; project full size.

Usage:
  compare_settings.py INPUT --vf FILTER --audio MODE
                      [--start S] [--end S] [--chunks 5] [--chunk-dur 120]
                      [--out-dir DIR]

Encodes --chunks short pieces spread evenly over the kept range (one long
sample can land on a busy part, e.g. scrolling a PDF, and wildly overstate
the size) four ways:
  A  baseline       every frame,       crf 20, original audio
  B  still 1 fps    still slides 1fps, crf 20, original audio
  C  recommended    still slides 1fps, crf 24, --audio MODE (64k mono / 96k stereo)
  D  smallest       still slides 1fps, crf 28, --audio MODE
and prints total sample size, projected full size and average fps.
Writes DIR/quality_compare.png: one frame (top-left quarter, full detail)
from A, C and D stacked top to bottom, to check text sharpness by eye.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402
from encode import build_cmd, AUDIO_CHOICES  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--vf", default=None)
    ap.add_argument("--audio", choices=AUDIO_CHOICES, default="mono")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--chunks", type=int, default=5)
    ap.add_argument("--chunk-dur", type=float, default=120)
    ap.add_argument("--out-dir")
    a = ap.parse_args()

    info = C.probe(a.input)
    start = C.parse_time(a.start) if a.start else 0.0
    end = C.parse_time(a.end) if a.end else info.duration
    kept = end - start
    n = max(1, a.chunks)
    cd = min(a.chunk_dur, kept / n)
    gap = (kept - n * cd) / n
    chunk_starts = [start + gap / 2 + i * (cd + gap) for i in range(n)]
    total = n * cd
    out = a.out_dir or os.path.join(os.getcwd(), "size-test")
    os.makedirs(out, exist_ok=True)

    variants = [
        ("A", "baseline", dict(still_fps=0, crf=20, audio="copy")),
        ("B", "still 1fps", dict(still_fps=1, crf=20, audio="copy")),
        ("C", "recommended", dict(still_fps=1, crf=24, audio=a.audio)),
        ("D", "smallest", dict(still_fps=1, crf=28, audio=a.audio)),
    ]
    print(f"{n} chunks x {cd:.0f}s at " + ", ".join(C.hms(s) for s in chunk_starts)
          + f"; kept length {C.hms(kept)}")
    rows = []
    for vid, name, kw in variants:
        size = frames = 0
        print(f"  encoding {vid} ({name}) ...", flush=True)
        for i, s0 in enumerate(chunk_starts):
            path = os.path.join(out, f"{vid}_{i}.mp4")
            cmd = build_cmd(a.input, path, vf=a.vf, start=s0, end=s0 + cd, src_fps=info.fps,
                            has_audio=info.has_audio, overwrite=True, preset="slow", **kw)
            cmd = [c for c in cmd if c != "-stats"]
            if subprocess.call(cmd) != 0:
                C.die(f"encode {vid} chunk {i} failed")
            size += os.path.getsize(path)
            frames += C.stream_stats(path)["frames"] or 0
        rows.append((vid, name, kw, size, frames))

    print(f"\n{'':2}{'setting':<13}{'crf':>4} {'audio':<11}{'samples':>9}{'full (proj.)':>14}{'avg fps':>9}{'vs A':>7}")
    base = rows[0][3]
    for vid, name, kw, size, frames in rows:
        aud = kw["audio"] if kw["audio"] != "copy" else "original"
        print(f"{vid:<2}{name:<13}{kw['crf']:>4} {aud:<11}{C.human_mb(size):>9}"
              f"{C.human_mb(int(size * kept / total)):>14}{frames / total:>9.1f}{(size / base - 1) * 100:>+6.0f}%")

    mid = n // 2
    pngs = []
    for vid in ("A", "C", "D"):
        p = os.path.join(out, f"q_{vid}.png")
        C.run([C.need_ffmpeg(), "-v", "error", "-y", "-ss", f"{cd / 2:.2f}",
               "-i", os.path.join(out, f"{vid}_{mid}.mp4"), "-frames:v", "1",
               "-vf", "crop=iw/2:ih/2:0:0", p])
        pngs.append(p)
    cmp_png = os.path.join(out, "quality_compare.png")
    C.run([C.need_ffmpeg(), "-v", "error", "-y", "-i", pngs[0], "-i", pngs[1], "-i", pngs[2],
           "-filter_complex", "vstack=inputs=3", cmp_png])
    print(f"\nquality check (top to bottom: A, C, D, top-left quarter at full detail): {cmp_png}")
    print("pick C unless text in C looks softer than A; pick D only if D still looks as sharp.")


if __name__ == "__main__":
    main()
