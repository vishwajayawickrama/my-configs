---
name: lecture-video-to-1080p
description: Convert a lecture / screen recording (OBS, Zoom, Teams; MP4, MKV, MOV) to a clean 1920x1080 file and shrink it. Detects and removes black bars, decides crop vs black bars vs stretch for a different aspect ratio (e.g. 16:10 -> 16:9), trims black/silent endings, cuts dead stretches, drops still-slide frames to 1 fps, and downmixes fake-stereo audio to mono. Use when the user asks to make a video 1080p / 1920x1080, remove black borders or letterboxing, fix the aspect ratio, trim the end of a recording, or reduce a lecture video's file size.
---

# Lecture video -> 1080p

Scripts do all measuring and all ffmpeg work. You only make the judgement
calls listed in **Decisions** and talk to the user. Never hand-write ffmpeg
commands for steps a script covers.

`S=~/.claude/skills/lecture-video-to-1080p/scripts` (call every script with
`python3 $S/<script>.py`; each has `--help`). Needs only `ffmpeg`
(`ffprobe` optional, numpy not needed).

## Rules

- **Never overwrite or delete the original.** Write outputs next to it:
  `<name> (1080p).mp4`, then `<name> (1080p, trimmed).mp4`,
  `<name> (1080p, small).mp4` if the user asks for steps separately, or a
  single `<name> (1080p).mp4` when everything is done in one encode.
  Offer (do not do) deleting intermediate files at the end, with the MB saved.
- Long runs (full analysis ~1 min/hour of video; full encode several
  minutes) go in the background (`run_in_background`), then verify.
- Work files (analysis, previews, size tests) go in a scratch/temp
  folder, not next to the video.
- Always **look at** the PNGs the scripts point to before deciding or
  reporting. Report numbers from script output, never from memory.

## Workflow

### 1. Analyse

```bash
python3 $S/analyze.py "INPUT" --out-dir "<scratch>/analysis"
```

Gives: source facts, picture area inside the bars per time segment,
geometry options table, black/silent stretches, audio channel verdict, and
a **SUGGESTED** block. Open every `preview:` PNG it lists.

### 2. Decide (see Decisions below) and tell the user in plain words

Say what the bars are (which sides, px), which geometry you'll use and its
effect (bars / stretch % / what gets cut), what you'd trim and why, and the
audio choice. Ask only for the judgement calls marked ASK.

### 3. Size test (only if the user wants a smaller file)

```bash
python3 $S/compare_settings.py "INPUT" --vf "<VF>" --audio <mode> [--start S] [--end E] --out-dir "<scratch>/size-test"
```

Open `quality_compare.png` (A top, C middle, D bottom). Default to **C**
(still slides 1 fps, crf 24, 64k mono). Pick D only if its text looks as
sharp as A. Tell the user the projected size; it usually comes out
**high** (real run: projected 180 MB, actual 135 MB), so say "about X or less".

### 4. Encode

```bash
python3 $S/encode.py "INPUT" "OUTPUT" --vf "<VF>" [--start S] [--end E] [--cut S-E ...] \
    --still-fps 1 --audio <mode> --crf 24
```

- `<VF>`: copy from analyze/geometry output, or
  `python3 $S/geometry.py --src WxH --box crop=W:H:X:Y --emit <ID>`.
- Only trimming an existing good file? `--copy --end E` (instant, lossless).
- Just resizing, no shrinking wanted? `--still-fps 0 --audio copy --crf 20`.

### 5. Verify

```bash
python3 $S/verify.py "OUTPUT" --source "INPUT" [--start S] [--end E] [--cut S-E ...] [--allow-bars]
```

Every line must be PASS (a WARN about bars is fine only inside segments
analyze.py listed as different, or with `--allow-bars` for fit/barsN).
Open the `_contact.png`. Then report: path, resolution, length, size
(before -> after), what was cut, and anything odd.

## Decisions

### Geometry (from section 3 of analyze output)

| Situation | Do |
|---|---|
| An `exact` row exists (bars removed, shape already 16:9 within 1%) | Use `exact`. No need to ask. |
| No bars, source already 1920x1080 | No `--vf`. |
| No bars, same shape, other size (e.g. 1280x720) | `stretch` row (it is 0% stretch). |
| Shape differs (e.g. 16:10 = 1680x1050 -> 16:9) | **ASK** with the table's numbers: `fit` (black side bars, no distortion), `stretch` (fills screen, ~11% wider), a `barsN` mix, or `fill`/`cropN` (cuts top/bottom). This user previously chose **`bars24`** (24 px bars each side, ~8% stretch) for 16:10 slides; offer it as the default. |
| User says "no black bars" | `stretch`, or `cropN`/`fill` if they also hate distortion. Warn that `fill` may cut slide titles/footers. |
| User wants bars on top/bottom to reduce stretch on a *taller* source | Explain: that makes stretch worse; only side bars reduce it (bars on all sides just shrink the picture). |

Segments with a different picture area: if cropping to the main area only
leaves thin extra bars (shown as "extra bar remains"), accept and mention
the time range. If it says "picture cut" by more than ~2% of the height,
show the user the preview PNG and ask.

### Trimming

- Trailing black >= 20 s: suggest `--end <black start>`. Mention any
  "sound inside trailing black" with its timestamp (the user may want to
  check it). Cut where the *picture* goes black, not where speech stops,
  unless the user asks for tighter.
- Leading black >= 10 s: suggest `--start`.
- "long dark stretch mid-video" with sound > 20%: usually screen sharing
  paused while the lecturer talks (Zoom shows a profile photo). **Do not
  cut** unless asked. Silent: offer `--cut S-E`.
- "Remove still frames" means `--still-fps 1`, not cutting time, unless
  the user clearly says to shorten the video. If unclear, ASK with:
  cut black ending / cut still+silent parts / keep length, smaller file.

### Audio

Use the verdict from section 5: `effectively-mono` -> `--audio mono`;
`left-dead`/`right-dead` -> `--audio mono-right`/`mono-left`;
`real-stereo` -> `--audio stereo --audio-bitrate 96k`. 64k mono is plenty
for speech. Use `--audio copy` only when the user wants audio untouched.

### Size expectations (tell the user honestly)

Dropping still frames alone saves little (~4-8%): x264 already stores
an unchanged frame almost free. Real savings come from audio (191 kb/s
stereo -> 64 kb/s mono) and crf 24. Typical total: about half the size.
Text at crf 24 is indistinguishable from crf 20 on slides.

## Gotchas (already handled by the scripts; don't reintroduce)

- `ffmpeg cropdetect` misses OBS/Zoom bars: they are dark **grey**
  (luma ~22), and timer/label overlays sit inside them. analyze.py tests
  only the middle 60% of each row/column with its own threshold.
- Bars can change mid-video (window resized, PDF opened). Sample the
  whole video, never one frame.
- zsh does not word-split `$var`: never build ffmpeg options in a shell
  variable. Scripts use argv lists.
- With `--cut`, the duration limit must be an *input* option or ffmpeg
  reads past `--end` to refill the output length.
- A single sample for size projection can land on a busy section and be
  4x off; compare_settings.py spreads 5 chunks.
- Output is variable frame rate when still frames are dropped; this is
  fine for players and keeps audio sync (verify checks it).
- yuv420 needs even crop/scale/pad numbers; geometry.py rounds.

## Worked examples (real runs)

1. Zoom recording 1680x1050, grey bars 52 px top/bottom, picture 1680x944
   -> `exact`, no question asked. Black from 1:14:48 to end (7:54 long,
   one 4 s sound inside) -> `--end 4488.36`. Audio L=R (side -91 dB) ->
   mono. 431 MB 1:22:42 -> 135 MB 1:14:48.
2. OBS recording 1680x1050, no bars, 16:10 -> user chose `bars24`
   (`scale=1872:1080,pad=1920:1080:24:0`), ~8% stretch, no crop.
