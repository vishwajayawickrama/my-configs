#!/usr/bin/env python3
"""Measure everything needed to convert a lecture recording to 1080p.

Usage:
  analyze.py INPUT [--out-dir DIR] [--target 1920x1080] [--every 60]

Prints a report and writes DIR/analysis.json plus preview PNGs:
  1. Source facts (size, fps, length, bitrates, audio channels).
  2. Black bars: the picture area of sampled frames (every --every s),
     grouped into time segments, so a window that changed size mid-way
     shows up as its own segment.
  3. Geometry options (crop / bars / stretch) for the main picture area.
  4. Black or silent stretches at the start and end (trim candidates).
  5. Whether the stereo audio is really mono.
  6. SUGGESTED next steps with ready-to-run arguments.

Nothing is changed or written next to the video.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402
import geometry as G  # noqa: E402


def segments(samples):
    """Merge consecutive samples with the same box key into time ranges."""
    segs = []
    for t, box in samples:
        if segs and segs[-1]["key"] == box.key:
            segs[-1]["end"] = t
            segs[-1]["n"] += 1
        else:
            segs.append({"key": box.key, "box": box, "start": t, "end": t, "n": 1})
    return segs


def compare_box(other: C.Box, main: C.Box) -> str:
    if other.black:
        return "dark screen (black, or only a small label/photo on dark)"
    parts = []
    dt, db = other.y - main.y, (main.y + main.h) - (other.y + other.h)
    dl, dr = other.x - main.x, (main.x + main.w) - (other.x + other.w)
    for name, d in (("top", dt), ("bottom", db), ("left", dl), ("right", dr)):
        if d > 2:
            parts.append(f"{d}px extra bar remains at {name}")
        elif d < -2:
            parts.append(f"{-d}px of picture cut at {name}")
    return "; ".join(parts) or "same as main area"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--out-dir", help="where to write analysis.json and PNGs (default: ./<name>-analysis)")
    ap.add_argument("--target", default="1920x1080")
    ap.add_argument("--every", type=float, default=60.0, help="seconds between sampled frames")
    ap.add_argument("--skip-scan", action="store_true", help="skip the black/silence scan (faster)")
    a = ap.parse_args()

    C.need_ffmpeg()
    info = C.probe(a.input)
    stem = os.path.splitext(os.path.basename(a.input))[0]
    out = a.out_dir or os.path.join(os.getcwd(), f"{stem}-analysis")
    os.makedirs(out, exist_ok=True)
    TW, TH = G.parse_wh(a.target)
    W, H = info.width, info.height
    rep = {"source": info.to_dict(), "target": [TW, TH]}

    print("== 1. SOURCE")
    print(f"  {W}x{H}  {info.fps:.2f} fps  {C.hms(info.duration)}  {C.human_mb(info.size_bytes)}"
          f"  video {info.vcodec} {info.vbitrate_kbps or '?'} kb/s")
    if info.has_audio:
        print(f"  audio {info.acodec} {info.channels}ch {info.sample_rate} Hz {info.abitrate_kbps or '?'} kb/s")
    else:
        print("  no audio stream")
    if info.sar not in ("1:1", "0:1", "N/A"):
        print(f"  WARNING: non-square pixels (SAR {info.sar}); geometry numbers assume square pixels")

    # ---- 2. bars
    print("\n== 2. BLACK BARS (sampled every %.0fs)" % a.every)
    samples = []
    for t in C.sample_times(info.duration, a.every):
        fr = C.grab_gray(a.input, t, W, H)
        if fr is not None:
            samples.append((t, C.detect_box(fr, W, H)))
    if not samples:
        C.die("could not decode any frames")
    counts = Counter(b.key for _, b in samples if not b.black)
    if not counts:
        C.die("every sampled frame is black")
    main_key = counts.most_common(1)[0][0]
    main_box = next(b for _, b in samples if b.key == main_key)
    tot = len(samples)
    has_bars = (main_box.w, main_box.h) != (W, H)
    print(f"  main picture area: {main_box.crop}  ({counts[main_key]}/{tot} samples)")
    if has_bars:
        print(f"  bars: top {main_box.y}px, bottom {H - main_box.y - main_box.h}px, "
              f"left {main_box.x}px, right {W - main_box.x - main_box.w}px")
    else:
        print("  no black bars in the main picture area")

    segs = segments(samples)
    print("  segments (time range: picture area -> effect of cropping to the main area):")
    seg_rows = []
    previews = {}
    for s in segs:
        eff = "MAIN" if s["key"] == main_key else compare_box(s["box"], main_box)
        print(f"    {C.hms(s['start']):>10} - {C.hms(s['end']):<10} {s['key']:<22} {eff}")
        seg_rows.append({"start": s["start"], "end": s["end"], "box": s["key"], "effect": eff})
        if s["key"] not in previews and not s["box"].black:
            png = os.path.join(out, f"frame_{int(s['start'])}s_{s['key'].replace('+', '_')}.png")
            C.save_png(a.input, s["start"], png)
            previews[s["key"]] = png
    rep["bars"] = {"main_box": main_box.crop, "has_bars": has_bars, "segments": seg_rows,
                   "preview_pngs": list(previews.values())}

    # ---- 3. geometry
    print("\n== 3. GEOMETRY OPTIONS for the main picture area")
    opts = G.options((W, H), (main_box.w, main_box.h, main_box.x, main_box.y), (TW, TH))
    G.print_table(opts, (W, H), (main_box.w, main_box.h, main_box.x, main_box.y), (TW, TH))
    rep["geometry_options"] = opts

    # ---- 4. black / silence
    trim = {}
    if not a.skip_scan:
        print("\n== 4. BLACK / SILENT STRETCHES (full decode, takes ~1 min per hour)")
        blacks, sils = C.black_silence_scan(a.input, info.has_audio)
        D = info.duration
        lead = next((b for b in blacks if b[0] <= 1.0), None)
        tail = next((b for b in blacks if b[1] >= D - 1.5), None)
        tail_sil = next((s for s in sils if s[1] is None or s[1] >= D - 1.5), None)
        lead_sil = next((s for s in sils if s[0] <= 0.5), None)
        if lead:
            print(f"  leading black: 0 - {C.hms(lead[1])}")
        if tail:
            print(f"  trailing black: {C.hms(tail[0])} - end ({C.hms(D - tail[0])} long)")
            inside = [(s1, s2) for (s0, s1), (s2, _) in zip(sils, sils[1:])
                      if s1 is not None and s1 > tail[0]]
            for s1, s2 in inside:
                print(f"    sound inside trailing black: {C.hms(s1)} - {C.hms(s2)} ({s2 - s1:.1f}s)")
            trim["sounds_in_trailing_black"] = inside
        if tail_sil:
            print(f"  audio silent from {C.hms(tail_sil[0])} to the end (last sound ends there)")
        if lead_sil:
            print(f"  audio silent at start until {C.hms(lead_sil[1] or 0)}")
        long_black = [b for b in blacks if b is not lead and b is not tail and b[1] - b[0] >= 30]
        def silent_share(b0, b1):
            tot = 0.0
            for s0, s1 in sils:
                s1 = D if s1 is None else s1
                tot += max(0.0, min(b1, s1) - max(b0, s0))
            return tot / max(1e-6, b1 - b0)

        for b in long_black:
            sp = 1 - silent_share(*b)
            print(f"  long dark stretch mid-video: {C.hms(b[0])} - {C.hms(b[1])} ({b[1] - b[0]:.0f}s),"
                  f" sound during {sp * 100:.0f}% of it"
                  + ("  -> probably screen share paused while talking: do NOT cut unless the user asks"
                     if sp > 0.2 else "  -> silent: cut candidate (ask the user), encode.py --cut"))
        if not (lead or tail or long_black):
            print("  no black stretches >= 5s at start/end")
        trim.update(lead_black=lead, tail_black=tail, tail_silence=tail_sil,
                    lead_silence=lead_sil, long_black=long_black, blacks=blacks)
        if tail:
            for dt in (-5, 5):
                t = max(0.0, min(D - 0.5, tail[0] + dt))
                png = os.path.join(out, f"around_tail_black_{'before' if dt < 0 else 'after'}.png")
                C.save_png(a.input, t, png)
                rep.setdefault("trim_pngs", []).append(png)
    rep["trim"] = trim

    # ---- 5. audio
    if info.has_audio:
        print("\n== 5. AUDIO CHANNELS")
        ar = C.audio_channels_report(a.input, info.channels)
        for k in ("left_db", "right_db", "mid_db", "side_db"):
            if k in ar:
                print(f"  {k:<9} {ar[k]:7.1f} dB")
        print(f"  verdict: {ar['verdict']} -> encode.py --audio {ar['advice']}   ({ar['detail']})")
        rep["audio"] = ar

    # ---- 6. suggestions
    print("\n== 6. SUGGESTED (the model must still confirm the judgement calls)")
    sug = {}
    ex = next((o for o in opts if o["id"] == "exact"), None)
    if ex:
        sug["geometry"] = ex["id"]
        print(f"  geometry: 'exact' -> --vf \"{ex['vf']}\"")
    else:
        sug["geometry"] = "ASK_USER"
        print("  geometry: shapes differ -> ASK the user: fit (bars), stretch, a barsN mix, or fill/cropN.")
    if trim.get("tail_black") and info.duration - trim["tail_black"][0] >= 20:
        sug["end"] = round(trim["tail_black"][0], 2)
        print(f"  trim: end at {sug['end']} ({C.hms(sug['end'])}) -> --end {sug['end']}"
              "  (tell the user about any sound inside the cut part)")
    if trim.get("lead_black") and trim["lead_black"][1] >= 10:
        sug["start"] = round(trim["lead_black"][1], 2)
        print(f"  trim: start at {sug['start']} -> --start {sug['start']}")
    if info.has_audio:
        sug["audio"] = rep["audio"]["advice"]
        print(f"  audio: --audio {sug['audio']} --audio-bitrate {'64k' if sug['audio'] != 'stereo' else '96k'}")
    print("  size: run compare_settings.py on a 10-min sample before the full encode")
    rep["suggested"] = sug

    jpath = os.path.join(out, "analysis.json")
    with open(jpath, "w") as f:
        json.dump(rep, f, indent=2, default=lambda o: o.__dict__)
    print(f"\nwrote {jpath}")
    for p in rep["bars"]["preview_pngs"] + rep.get("trim_pngs", []):
        print(f"preview: {p}")


if __name__ == "__main__":
    main()
