#!/usr/bin/env python3
"""Check an encoded file and make a contact sheet to look at.

Usage:
  verify.py OUTPUT [--expect 1920x1080] [--source INPUT] [--start S] [--end S] [--cut S-E ...]

Checks (prints PASS/WARN/FAIL per line, exit code 1 on any FAIL):
  - resolution and square pixels
  - length: matches the source's kept range (--source with the same
    --start/--end used for encoding)
  - audio/video end within 1.5 s of each other (sync)
  - no leftover black bars on 6 frames spread across the video
Writes <name>_contact.png (6 frames, 3x2) into the current directory.
LOOK at it before reporting success.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402
import geometry as G  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output")
    ap.add_argument("--expect", default="1920x1080")
    ap.add_argument("--source")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--cut", action="append", default=[], metavar="S-E",
                    help="same --cut values given to encode.py")
    ap.add_argument("--allow-bars", action="store_true", help="bars were added on purpose (fit / barsN)")
    a = ap.parse_args()

    fails = 0

    def say(level, msg):
        nonlocal fails
        fails += level == "FAIL"
        print(f"{level:<5} {msg}")

    info = C.probe(a.output)
    TW, TH = G.parse_wh(a.expect)
    print(f"{a.output}\n  {info.width}x{info.height}  {C.hms(info.duration)}  {C.human_mb(info.size_bytes)}"
          f"  video {info.vbitrate_kbps or '?'} kb/s  audio {info.channels}ch {info.abitrate_kbps or '?'} kb/s")

    say("PASS" if (info.width, info.height) == (TW, TH) else "FAIL",
        f"resolution {info.width}x{info.height} (want {TW}x{TH})")
    say("PASS" if info.sar in ("1:1", "0:1", "N/A") else "WARN", f"pixel aspect {info.sar}")

    if a.source:
        src = C.probe(a.source)
        s = C.parse_time(a.start) if a.start else 0.0
        e = C.parse_time(a.end) if a.end else src.duration
        from encode import parse_cuts
        want = e - s - sum(c1 - c0 for c0, c1 in parse_cuts(a.cut))
        diff = abs(info.duration - want)
        say("PASS" if diff <= 1.5 else "FAIL",
            f"length {C.hms(info.duration)} vs expected {C.hms(want)} (diff {diff:.2f}s)")

    st = C.stream_stats(a.output)
    if st["video_end"] is not None and st["audio_end"] is not None:
        d = abs(st["video_end"] - st["audio_end"])
        say("PASS" if d <= 1.5 else "FAIL",
            f"video ends {C.hms(st['video_end'])}, audio ends {C.hms(st['audio_end'])} (diff {d:.2f}s)")
    if st["frames"] and info.duration:
        print(f"      average fps {st['frames'] / info.duration:.2f} ({st['frames']} frames)")

    times = [info.duration * f for f in (0.03, 0.2, 0.4, 0.6, 0.8, 0.97)]
    bars_seen = []
    for t in times:
        fr = C.grab_gray(a.output, t, info.width, info.height)
        if fr is None:
            continue
        b = C.detect_box(fr, info.width, info.height)
        if b.black:
            bars_seen.append(f"{C.hms(t)} all black")
        elif (b.w, b.h) != (info.width, info.height):
            bars_seen.append(f"{C.hms(t)} {b.key}")
    if bars_seen:
        say("PASS" if a.allow_bars else "WARN",
            "bars/black found at: " + "; ".join(bars_seen)
            + ("" if a.allow_bars else "  (expected only where analyze.py showed other segments)"))
    else:
        say("PASS", "no black bars on 6 sampled frames")

    stem = os.path.splitext(os.path.basename(a.output))[0]
    sheet = os.path.join(os.getcwd(), f"{stem}_contact.png")
    inputs, chains = [], []
    for i, t in enumerate(times):
        inputs += ["-ss", f"{t:.2f}", "-i", a.output]
        chains.append(f"[{i}:v]trim=end_frame=1,scale=640:-2,setsar=1[f{i}]")
    graph = ";".join(chains) + ";" + "".join(f"[f{i}]" for i in range(6)) + \
        "xstack=inputs=6:layout=0_0|w0_0|w0+w1_0|0_h0|w0_h0|w0+w1_h0[out]"
    C.run([C.need_ffmpeg(), "-v", "error", "-y"] + inputs +
          ["-filter_complex", graph, "-map", "[out]", "-frames:v", "1", sheet])
    print(f"\ncontact sheet (look at it): {sheet}")
    print("frames at: " + ", ".join(C.hms(t) for t in times))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
