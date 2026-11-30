#!/usr/bin/env python3
"""Encode a lecture video with the choices made from analyze.py.

Usage:
  encode.py INPUT OUTPUT [--vf FILTER] [--start S] [--end S]
            [--still-fps 1|0] [--audio copy|mono|mono-left|mono-right|stereo]
            [--audio-bitrate 64k] [--crf 24] [--preset slow]
            [--sample START DURATION] [--copy] [--overwrite] [--dry-run]

  --vf        geometry filter: copy it from analyze.py / geometry.py output
              (e.g. "crop=1680:944:0:52,scale=1920:1080:flags=lanczos,setsar=1")
  --start/--end  keep only this part (seconds or h:mm:ss)
  --still-fps N  drop repeated frames so still slides play at N fps (0 = off).
                 Movement (pen, cursor, slide changes) stays full speed.
                 Output is variable frame rate; audio is untouched, so sync holds.
  --audio     copy = keep original audio as is
              mono = average both channels (use when analyze says effectively-mono)
              mono-left / mono-right = take one channel (when the other is dead)
              stereo = re-encode keeping 2 channels
  --sample    encode only DURATION seconds from START (for size tests)
  --cut S-E   remove a middle part (repeatable), e.g. --cut 1166-1302 or
              --cut 19:26-21:42. Needs --audio other than copy.
  --copy      no re-encode at all, only trim (instant, no quality change;
              a --start cut snaps to the previous keyframe)

Never overwrites the input. Prints the exact ffmpeg command it runs.
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402

AUDIO_CHOICES = ("copy", "mono", "mono-left", "mono-right", "stereo")


def build_cmd(inp, out, *, vf=None, start=None, end=None, still_fps=1.0,
              audio="copy", audio_bitrate=None, crf=24, preset="slow",
              copy=False, src_fps=None, has_audio=True, overwrite=False, cuts=None):
    ff = C.need_ffmpeg()
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-stats", "-y" if overwrite else "-n"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    if end is not None:  # input option: stop READING at end (an output -t would read past it after --cut)
        cmd += ["-t", f"{end - (start or 0):.3f}"]
    cmd += ["-i", inp]
    cmd += ["-map", "0:v:0"] + (["-map", "0:a:0"] if has_audio else [])

    if copy:
        return cmd + ["-c", "copy", "-movflags", "+faststart", out]

    filters = [vf] if vf else []
    afilters = []
    if cuts:
        # times inside the trimmed range are relative to --start
        off = start or 0.0
        cond = "+".join(f"between(t,{c0 - off:.3f},{c1 - off:.3f})" for c0, c1 in cuts)
        filters += [f"select='not({cond})'", "setpts=N/FRAME_RATE/TB"]
        afilters += [f"aselect='not({cond})'", "asetpts=N/SR/TB"]
    if still_fps and still_fps > 0:
        fps = src_fps or 24.0
        max_drop = max(1, round(fps / still_fps) - 1)
        filters.append(f"mpdecimate=max={max_drop}")
    if filters:
        cmd += ["-vf", ",".join(filters)]
    if still_fps and still_fps > 0:
        cmd += ["-fps_mode", "vfr"]
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-tune", "stillimage", "-pix_fmt", "yuv420p"]

    if has_audio:
        if audio == "copy":
            cmd += ["-c:a", "copy"]
        else:
            br = audio_bitrate or ("96k" if audio == "stereo" else "64k")
            if audio == "mono-left":
                afilters.append("pan=mono|c0=c0")
            elif audio == "mono-right":
                afilters.append("pan=mono|c0=c1")
            if afilters:
                cmd += ["-af", ",".join(afilters)]
            if audio == "mono":
                cmd += ["-ac", "1"]
            elif audio == "stereo":
                cmd += ["-ac", "2"]
            cmd += ["-c:a", "aac", "-b:a", br]
    return cmd + ["-movflags", "+faststart", out]


def parse_cuts(items):
    cuts = []
    for it in items:
        if "-" not in it:
            C.die(f"bad --cut '{it}', expected START-END")
        x, y = it.split("-", 1)
        c0, c1 = C.parse_time(x), C.parse_time(y)
        if c1 <= c0:
            C.die(f"bad --cut '{it}': end before start")
        cuts.append((c0, c1))
    return sorted(cuts)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--vf")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--still-fps", type=float, default=1.0)
    ap.add_argument("--audio", choices=AUDIO_CHOICES, default="copy")
    ap.add_argument("--audio-bitrate")
    ap.add_argument("--crf", type=int, default=24)
    ap.add_argument("--preset", default="slow")
    ap.add_argument("--sample", nargs=2, metavar=("START", "DURATION"))
    ap.add_argument("--cut", action="append", default=[], metavar="S-E")
    ap.add_argument("--copy", action="store_true")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if os.path.abspath(a.input) == os.path.abspath(a.output):
        C.die("output must differ from input (the original is never overwritten)")
    if os.path.exists(a.output) and not a.overwrite:
        C.die(f"output exists: {a.output} (pass --overwrite to replace it)")
    if a.copy and (a.vf or a.audio != "copy" or a.cut):
        C.die("--copy only trims start/end; it cannot apply --vf, --cut or change audio")
    cuts = parse_cuts(a.cut)
    if cuts and a.audio == "copy":
        C.die("--cut needs the audio re-encoded: pass --audio mono or --audio stereo")

    info = C.probe(a.input)
    start = C.parse_time(a.start) if a.start else None
    end = C.parse_time(a.end) if a.end else None
    if a.sample:
        start = C.parse_time(a.sample[0])
        end = start + C.parse_time(a.sample[1])
    if end is not None and end > info.duration:
        end = None

    cmd = build_cmd(a.input, a.output, vf=a.vf, start=start, end=end,
                    still_fps=0 if a.copy else a.still_fps, audio=a.audio,
                    audio_bitrate=a.audio_bitrate, crf=a.crf, preset=a.preset,
                    copy=a.copy, src_fps=info.fps, has_audio=info.has_audio,
                    overwrite=a.overwrite, cuts=cuts)
    print("running:", shlex.join(cmd), flush=True)
    if a.dry_run:
        return
    rc = subprocess.call(cmd)
    if rc != 0:
        C.die(f"ffmpeg failed with code {rc}")
    print(f"\ndone: {a.output}  {C.human_mb(os.path.getsize(a.output))}")
    print("next: verify.py on the output")


if __name__ == "__main__":
    main()
