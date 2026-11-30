"""Shared helpers for the lecture-video-to-1080p scripts.

Pure standard library (no numpy). Needs only `ffmpeg` on PATH; uses
`ffprobe` when present but never requires it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, asdict, field

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

# A pixel row/column counts as "bar" when every sampled pixel is at most
# this bright (8-bit luma) and the spread inside it is small. OBS/Zoom
# letterboxing is often dark grey (~16-30), not pure black, which is why
# ffmpeg's cropdetect misses it.
BAR_MAX_LUMA = 40
BAR_MAX_SPREAD = 14


def die(msg: str, code: int = 1) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def need_ffmpeg() -> str:
    if not FFMPEG:
        die("ffmpeg not found on PATH. Install it (e.g. `brew install ffmpeg`).")
    return FFMPEG


def run(cmd: list[str], capture: bool = True, check: bool = True) -> subprocess.CompletedProcess:
    """Run a command with an argv list (never a shell string)."""
    p = subprocess.run(cmd, stdout=subprocess.PIPE if capture else None,
                       stderr=subprocess.PIPE if capture else None)
    if check and p.returncode != 0:
        err = p.stderr.decode(errors="replace")[-2000:] if capture and p.stderr else ""
        die(f"command failed ({p.returncode}): {' '.join(cmd[:6])} ...\n{err}")
    return p


def hms(sec: float) -> str:
    sec = max(0.0, float(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}" if h else f"{int(m)}:{s:05.2f}"


def parse_time(s: str) -> float:
    """Accept seconds ('4488.3') or [h:]mm:ss(.ms)."""
    s = str(s).strip()
    if ":" not in s:
        return float(s)
    parts = [float(p) for p in s.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


# --------------------------------------------------------------------------
# Probe
# --------------------------------------------------------------------------
@dataclass
class Info:
    path: str
    duration: float = 0.0
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    vbitrate_kbps: int | None = None
    has_audio: bool = False
    acodec: str = ""
    channels: int = 0
    sample_rate: int = 0
    abitrate_kbps: int | None = None
    sar: str = "1:1"

    def to_dict(self):
        return asdict(self)


def probe(path: str) -> Info:
    if not os.path.isfile(path):
        die(f"input not found: {path}")
    info = Info(path=path, size_bytes=os.path.getsize(path))
    if FFPROBE:
        p = run([FFPROBE, "-v", "error", "-print_format", "json",
                 "-show_format", "-show_streams", path])
        d = json.loads(p.stdout or b"{}")
        info.duration = float(d.get("format", {}).get("duration", 0) or 0)
        for s in d.get("streams", []):
            if s.get("codec_type") == "video" and not info.width:
                info.width, info.height = int(s["width"]), int(s["height"])
                info.vcodec = s.get("codec_name", "")
                num, _, den = (s.get("avg_frame_rate") or s.get("r_frame_rate") or "0/1").partition("/")
                info.fps = float(num) / float(den or 1) if float(den or 1) else 0.0
                if s.get("bit_rate"):
                    info.vbitrate_kbps = int(s["bit_rate"]) // 1000
                info.sar = s.get("sample_aspect_ratio", "1:1") or "1:1"
            elif s.get("codec_type") == "audio" and not info.has_audio:
                info.has_audio = True
                info.acodec = s.get("codec_name", "")
                info.channels = int(s.get("channels", 0))
                info.sample_rate = int(s.get("sample_rate", 0))
                if s.get("bit_rate"):
                    info.abitrate_kbps = int(s["bit_rate"]) // 1000
        return info

    # Fallback: parse `ffmpeg -i` banner.
    p = run([need_ffmpeg(), "-hide_banner", "-i", path], check=False)
    txt = p.stderr.decode(errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", txt)
    if m:
        info.duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    for line in txt.splitlines():
        if "Video:" in line and not info.width:
            m = re.search(r"Video: (\w+)", line)
            info.vcodec = m[1] if m else ""
            m = re.search(r", (\d{2,5})x(\d{2,5})", line)
            if m:
                info.width, info.height = int(m[1]), int(m[2])
            m = re.search(r"([\d.]+) fps", line)
            info.fps = float(m[1]) if m else 0.0
            m = re.search(r"(\d+) kb/s", line)
            info.vbitrate_kbps = int(m[1]) if m else None
            m = re.search(r"SAR (\d+:\d+)", line)
            info.sar = m[1] if m else "1:1"
        elif "Audio:" in line and not info.has_audio:
            info.has_audio = True
            m = re.search(r"Audio: (\w+)", line)
            info.acodec = m[1] if m else ""
            m = re.search(r"(\d+) Hz, ([\w.()]+)", line)
            if m:
                info.sample_rate = int(m[1])
                lay = m[2]
                info.channels = {"mono": 1, "stereo": 2}.get(lay, 6 if lay.startswith("5.1") else 2)
            m = re.search(r"(\d+) kb/s", line)
            info.abitrate_kbps = int(m[1]) if m else None
    if not info.width:
        die(f"no video stream found in {path}")
    return info


# --------------------------------------------------------------------------
# Frames and bar detection
# --------------------------------------------------------------------------
def grab_gray(path: str, t: float, w: int, h: int) -> bytes | None:
    """One full-resolution 8-bit grayscale frame at time t (seconds)."""
    p = run([need_ffmpeg(), "-v", "error", "-ss", f"{t:.3f}", "-i", path,
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], check=False)
    buf = p.stdout or b""
    return buf if len(buf) >= w * h else None


def save_png(path: str, t: float, out_png: str, width: int = 960, vf_extra: str | None = None) -> str:
    vf = f"scale={width}:-2"
    if vf_extra:
        vf = f"{vf_extra},{vf}"
    run([need_ffmpeg(), "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", path,
         "-frames:v", "1", "-vf", vf, out_png])
    return out_png


def _is_bar(seg: bytes) -> bool:
    if not seg:
        return False
    hi = max(seg)
    return hi <= BAR_MAX_LUMA and hi - min(seg) <= BAR_MAX_SPREAD


@dataclass
class Box:
    """Picture area inside the bars: crop=w:h:x:y in source pixels."""
    w: int
    h: int
    x: int
    y: int
    black: bool = False  # the whole frame is bar-coloured

    @property
    def key(self) -> str:
        return "DARK" if self.black else f"{self.w}x{self.h}+{self.x}+{self.y}"

    @property
    def crop(self) -> str:
        return f"crop={self.w}:{self.h}:{self.x}:{self.y}"


def detect_box(frame: bytes, W: int, H: int) -> Box:
    """Find the non-bar rectangle.

    Rows are tested over the middle 60% of columns and columns over the
    middle 60% of the picture rows, so corner overlays (recording timers,
    page-size labels, watermarks) sitting inside a bar do not hide it.
    """
    x0, x1 = int(W * 0.2), int(W * 0.8)

    def row_bar(y: int) -> bool:
        return _is_bar(frame[y * W + x0: y * W + x1])

    top = 0
    while top < H and row_bar(top):
        top += 1
    if top >= H:
        return Box(W, H, 0, 0, black=True)
    bot = H - 1
    while bot > top and row_bar(bot):
        bot -= 1

    ph = bot - top + 1
    y0 = top + int(ph * 0.2)
    y1 = top + max(int(ph * 0.8), int(ph * 0.2) + 1)

    def col_bar(x: int) -> bool:
        return _is_bar(frame[y0 * W + x: y1 * W: W])

    left = 0
    while left < W and col_bar(left):
        left += 1
    right = W - 1
    while right > left and col_bar(right):
        right -= 1

    # yuv420 needs even sizes/offsets: shrink inward to even numbers.
    x = left + (left % 2)
    y = top + (top % 2)
    w = (right + 1 - x) // 2 * 2
    h = (bot + 1 - y) // 2 * 2
    # A dark screen with only a small label/avatar/spinner is not a picture.
    return Box(w, h, x, y, black=w * h < 0.10 * W * H)


def sample_times(duration: float, every: float = 60.0, min_n: int = 20, max_n: int = 150) -> list[float]:
    n = int(duration // every)
    n = max(min_n, min(max_n, n))
    step = duration / (n + 1)
    return [round(step * (i + 1), 3) for i in range(n)]


# --------------------------------------------------------------------------
# Black / silence scan (one decode pass)
# --------------------------------------------------------------------------
def black_silence_scan(path: str, has_audio: bool, black_min: float = 5.0,
                       silence_db: float = -50.0, silence_min: float = 2.0):
    cmd = [need_ffmpeg(), "-hide_banner", "-nostats", "-i", path,
           "-map", "0:v:0", "-vf",
           f"scale=320:-2,blackdetect=d={black_min}:pic_th=0.95:pix_th=0.15"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", f"silencedetect=n={silence_db}dB:d={silence_min}"]
    cmd += ["-f", "null", "-"]
    p = run(cmd, check=False)
    txt = p.stderr.decode(errors="replace")
    blacks = [(float(a), float(b)) for a, b in
              re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", txt)]
    silences, start = [], None
    for kind, val in re.findall(r"silence_(start|end): ([\d.\-e]+)", txt):
        v = max(0.0, float(val))
        if kind == "start":
            start = v
        elif start is not None:
            silences.append((start, v))
            start = None
    if start is not None:
        silences.append((start, None))  # silent until the end
    return blacks, silences


# --------------------------------------------------------------------------
# Audio channel analysis
# --------------------------------------------------------------------------
def _mean_volume(path: str, pan: str) -> float:
    p = run([need_ffmpeg(), "-hide_banner", "-nostats", "-i", path, "-vn",
             "-af", f"pan=mono|c0={pan},volumedetect", "-f", "null", "-"], check=False)
    m = re.search(r"mean_volume: ([\-\d.]+) dB", p.stderr.decode(errors="replace"))
    return float(m[1]) if m else -91.0


def audio_channels_report(path: str, channels: int) -> dict:
    """Decide whether downmixing to mono is lossless in practice."""
    if channels < 2:
        return {"verdict": "already-mono", "advice": "mono", "detail": "source has 1 channel"}
    left = _mean_volume(path, "c0")
    right = _mean_volume(path, "c1")
    mid = _mean_volume(path, "0.5*c0+0.5*c1")
    side = _mean_volume(path, "0.5*c0-0.5*c1")
    r = {"left_db": left, "right_db": right, "mid_db": mid, "side_db": side}
    dead = -70.0
    if left <= dead and right > dead + 20:
        r.update(verdict="left-dead", advice="mono-right",
                 detail="left channel is silent; take mono from the RIGHT channel (averaging would lose 6 dB)")
    elif right <= dead and left > dead + 20:
        r.update(verdict="right-dead", advice="mono-left",
                 detail="right channel is silent; take mono from the LEFT channel (averaging would lose 6 dB)")
    elif mid - side >= 20:
        r.update(verdict="effectively-mono", advice="mono",
                 detail=f"L-R difference is {mid - side:.0f} dB below the mix: the two channels carry the same sound")
    else:
        r.update(verdict="real-stereo", advice="stereo",
                 detail=f"L-R difference only {mid - side:.0f} dB below the mix: channels differ, keep stereo")
    return r


def human_mb(n: int) -> str:
    return f"{n / 1e6:.0f} MB" if n >= 10e6 else f"{n / 1e6:.1f} MB"


# --------------------------------------------------------------------------
# Stream end times / frame counts (no decode: -c copy to null)
# --------------------------------------------------------------------------
def stream_stats(path: str) -> dict:
    """Video frame count and the last timestamp of the video and audio streams."""
    def last(sel: str):
        p = run([need_ffmpeg(), "-hide_banner", "-i", path, "-map", sel, "-c", "copy",
                 "-f", "null", "-"], check=False)
        txt = p.stderr.decode(errors="replace").replace("\r", "\n")
        times = re.findall(r"time=(\d+):(\d+):([\d.]+)", txt)
        frames = re.findall(r"frame=\s*(\d+)", txt)
        t = None
        if times:
            h, m, s = times[-1]
            t = int(h) * 3600 + int(m) * 60 + float(s)
        return t, (int(frames[-1]) if frames else None)

    v_end, frames = last("0:v:0")
    a_end, _ = last("0:a:0?")
    return {"video_end": v_end, "audio_end": a_end, "frames": frames}
