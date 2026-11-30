#!/usr/bin/env python3
"""Every way to fit a picture area into a target frame, with exact numbers.

Usage:
  geometry.py --src 1680x1050 [--box crop=1680:944:0:52] [--target 1920x1080] [--step 24]
  geometry.py ... --emit <ID>     # print only that option's ffmpeg -vf string

The picture area (--box) is what is left after removing black bars; omit it
when the video has no bars. Options listed:

  exact     bars removed and the picture is already the target shape (<=1% off)
  fit       scale evenly, fill the rest with black bars (no distortion, no loss)
  fill      scale evenly, cut the overflow off two edges (no distortion, no bars)
  stretch   scale straight to the target size (no bars, no loss, distorted)
  barsN     in between fit and stretch: N px bars per side, less stretch
  cropN     in between stretch and fill: N% of the picture cut, less stretch

Stretch % = how much wider (or taller) shapes look than they really are.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def even(v: float) -> int:
    return int(round(v / 2.0)) * 2


def parse_wh(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*[x:]\s*(\d+)\s*", s)
    if not m:
        raise SystemExit(f"bad size '{s}', expected like 1920x1080")
    return int(m[1]), int(m[2])


def parse_box(s: str, src: tuple[int, int]) -> tuple[int, int, int, int]:
    s = s.strip().removeprefix("crop=")
    nums = [int(n) for n in re.split(r"[:x+]", s) if n]
    if len(nums) == 2:  # WxH, assume centred
        w, h = nums
        return w, h, (src[0] - w) // 2 // 2 * 2, (src[1] - h) // 2 // 2 * 2
    if len(nums) == 4:
        return tuple(nums)  # type: ignore[return-value]
    raise SystemExit(f"bad box '{s}', expected crop=W:H:X:Y")


def stretch_pct(src_w, src_h, out_w, out_h) -> float:
    """>0: picture looks wider than reality. <0: looks taller."""
    return ((out_w / src_w) / (out_h / src_h) - 1.0) * 100.0


def options(src, box, target, step=24):
    SW, SH = src
    cw, ch, cx, cy = box
    TW, TH = target
    has_bars = (cw, ch) != (SW, SH)
    base = [f"crop={cw}:{ch}:{cx}:{cy}"] if has_bars else []
    scale = "flags=lanczos"
    tail = ["setsar=1"]
    opts = []

    def add(oid, name, pic_w, pic_h, bars_lr, bars_tb, lost, vf, note=""):
        opts.append(dict(id=oid, name=name, picture=f"{pic_w}x{pic_h}",
                         bars_lr=bars_lr, bars_tb=bars_tb,
                         stretch=stretch_pct(*lost["kept"], pic_w, pic_h),
                         lost_pct=lost["pct"], lost_desc=lost["desc"],
                         vf=",".join(vf), note=note))

    no_loss = {"kept": (cw, ch), "pct": 0.0, "desc": "-"}
    full = stretch_pct(cw, ch, TW, TH)

    if abs(full) <= 1.0:
        add("exact", "remove bars, scale (shape already matches)", TW, TH, 0, 0, no_loss,
            base + [f"scale={TW}:{TH}:{scale}"] + tail, "RECOMMENDED: no bars, no visible distortion")

    if abs(full) <= 1.0:
        return opts  # nothing else is worth offering

    # fit (uniform, pad)
    k = min(TW / cw, TH / ch)
    pw, ph = min(TW, even(cw * k)), min(TH, even(ch * k))
    lr, tb = (TW - pw) // 2, (TH - ph) // 2
    add("fit", "scale evenly + black bars", pw, ph, lr, tb, no_loss,
        base + [f"scale={pw}:{ph}:{scale}", f"pad={TW}:{TH}:{lr}:{tb}"] + tail)

    # fill (uniform, crop overflow) - crop in source space first
    if cw / ch < TW / TH:  # source taller -> cut top/bottom
        kh = min(ch, even(cw * TH / TW)); kw = cw
        ox, oy = cx, cy + even((ch - kh) / 2)
        desc = f"~{(ch - kh) // 2}px top + bottom (source px)"
        pct = (ch - kh) / ch * 100
    else:  # source wider -> cut left/right
        kw = min(cw, even(ch * TW / TH)); kh = ch
        ox, oy = cx + even((cw - kw) / 2), cy
        desc = f"~{(cw - kw) // 2}px left + right (source px)"
        pct = (cw - kw) / cw * 100
    if pct > 0.05:
        add("fill", "scale evenly + cut overflow", TW, TH, 0, 0,
            {"kept": (kw, kh), "pct": pct, "desc": desc},
            [f"crop={kw}:{kh}:{ox}:{oy}", f"scale={TW}:{TH}:{scale}"] + tail)

    if True:
        add("stretch", "stretch to fill", TW, TH, 0, 0, no_loss,
            base + [f"scale={TW}:{TH}:{scale}"] + tail)

        # ladder: bars vs stretch
        if pw < TW:  # side bars
            b = lr - step
            while b > 0:
                w = TW - 2 * b
                add(f"bars{b}", f"{b}px side bars + some stretch", w, TH, b, 0, no_loss,
                    base + [f"scale={w}:{TH}:{scale}", f"pad={TW}:{TH}:{b}:0"] + tail)
                b -= step
        elif ph < TH:  # top/bottom bars
            b = tb - step
            while b > 0:
                h = TH - 2 * b
                add(f"bars{b}", f"{b}px top/bottom bars + some stretch", TW, h, 0, b, no_loss,
                    base + [f"scale={TW}:{h}:{scale}", f"pad={TW}:{TH}:0:{b}"] + tail)
                b -= step

        # ladder: crop vs stretch (25/50/75% of the way to 'fill')
        for frac in (0.25, 0.5, 0.75):
            if cw / ch < TW / TH:
                kh2 = even(ch - (ch - kh) * frac); kw2 = cw
                ox2, oy2 = cx, cy + even((ch - kh2) / 2)
                d = f"{(ch - kh2) // 2}px top + bottom (source px)"; p = (ch - kh2) / ch * 100
            else:
                kw2 = even(cw - (cw - kw) * frac); kh2 = ch
                ox2, oy2 = cx + even((cw - kw2) / 2), cy
                d = f"{(cw - kw2) // 2}px left + right (source px)"; p = (cw - kw2) / cw * 100
            add(f"crop{round(p)}", "cut a little + stretch the rest", TW, TH, 0, 0,
                {"kept": (kw2, kh2), "pct": p, "desc": d},
                [f"crop={kw2}:{kh2}:{ox2}:{oy2}", f"scale={TW}:{TH}:{scale}"] + tail)
    return opts


def print_table(opts, src, box, target):
    cw, ch, _, _ = box
    print(f"source {src[0]}x{src[1]}  picture area {cw}x{ch} (aspect {cw / ch:.3f})"
          f"  target {target[0]}x{target[1]} (aspect {target[0] / target[1]:.3f})")
    print(f"{'ID':<9}{'picture':<11}{'bars L/R':>9}{'bars T/B':>9}{'stretch':>9}{'cut':>7}  what")
    for o in opts:
        print(f"{o['id']:<9}{o['picture']:<11}{o['bars_lr']:>7}px{o['bars_tb']:>7}px"
              f"{o['stretch']:>+8.1f}%{o['lost_pct']:>6.1f}%  {o['name']}"
              + (f"  [{o['lost_desc']}]" if o['lost_pct'] > 0 else "")
              + (f"  <- {o['note']}" if o['note'] else ""))
    print("\nffmpeg -vf for each option:")
    for o in opts:
        print(f"  {o['id']:<9}{o['vf']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True, help="source frame size, e.g. 1680x1050")
    ap.add_argument("--box", help="picture area inside bars, crop=W:H:X:Y (omit if no bars)")
    ap.add_argument("--target", default="1920x1080")
    ap.add_argument("--step", type=int, default=24, help="bar ladder step in px per side")
    ap.add_argument("--emit", help="print only the -vf string of this option ID")
    a = ap.parse_args()
    src = parse_wh(a.src)
    box = parse_box(a.box, src) if a.box else (src[0], src[1], 0, 0)
    target = parse_wh(a.target)
    opts = options(src, box, target, a.step)
    if a.emit:
        for o in opts:
            if o["id"] == a.emit:
                print(o["vf"]); return
        raise SystemExit(f"no option '{a.emit}'. IDs: {', '.join(o['id'] for o in opts)}")
    print_table(opts, src, box, target)


if __name__ == "__main__":
    main()
