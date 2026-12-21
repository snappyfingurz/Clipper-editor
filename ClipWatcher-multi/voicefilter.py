"""voicefilter.py — keep the streamer's speech in the captions, drop in-game dialogue.

The stream has one mixed audio track, so whisper transcribes everything: the
streamer AND the game characters. But when a game character talks, most games show
subtitles at the bottom-centre of the screen. So: scan that strip of the
clip twice a second for subtitle-like text (white letters = many sharp light/dark
edges in a row), and drop every caption line that was spoken while game
subtitles were on screen.

    filter_srt(ffmpeg, clip.mp4, clip.srt)   # clip.srt -> streamer only, clip.full.srt = everything

Standard library + ffmpeg only.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

# where the game puts its dialogue subtitles (fractions of the frame): the usual bottom-centre
# strip (fits GTA and most games). Per channel: [clip] game_subtitle_box = [x, y, w, h]
STRIP = (0.18, 0.84, 0.64, 0.11)       # x, y, w, h
FPS = 2
# byte -> class: '#' bright (text), '_' dark (background/shadow), '.' in between
_CLS = bytes((35 if v > 200 else 95 if v < 120 else 46) for v in range(256))


def subtitle_frames(ffmpeg: str, clip: Path, strip=STRIP, fps=FPS) -> list[tuple[float, int]]:
    """[(time, rows_with_text), ...] for the subtitle strip, `fps` samples per second."""
    x, y, w, h = strip
    # probe the frame size so we know the raw strip dimensions
    r = subprocess.run([ffmpeg.replace("ffmpeg", "ffprobe") if "ffmpeg" in ffmpeg else "ffprobe",
                        "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(clip)], capture_output=True, text=True)
    try:
        fw, fh = [int(v) for v in r.stdout.strip().split(",")[:2]]
    except ValueError:
        return []
    sw, sh = int(fw * w) // 2 * 2, int(fh * h) // 2 * 2
    sx, sy = int(fw * x), int(fh * y)
    p = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(clip),
                        "-vf", f"fps={fps},crop={sw}:{sh}:{sx}:{sy},format=gray",
                        "-f", "rawvideo", "-"], capture_output=True, timeout=600)
    data, size = p.stdout, sw * sh
    out = []
    for i in range(len(data) // size):
        frame = data[i * size:(i + 1) * size].translate(_CLS)
        rows = 0
        for row_start in range(0, size, sw):
            row = frame[row_start:row_start + sw]
            if row.count(b"#_") + row.count(b"_#") >= 10:
                rows += 1
        out.append(((i + 0.5) / fps, rows))
    return out


def _parse_srt(text: str):
    blocks = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        tl = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if tl is None:
            continue
        a, b = [x.strip() for x in lines[tl].split("-->")]
        blocks.append((_t(a), _t(b), lines[tl], "\n".join(lines[tl + 1:])))
    return blocks


def _t(s: str) -> float:
    h, m, sec = s.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(sec)


def filter_srt(ffmpeg: str, clip: Path, srt: Path, min_rows: int = 6, share: float = 0.5,
               strip=None) -> tuple[int, int]:
    """Rewrite `srt` keeping only lines NOT spoken over game subtitles; the original
    goes to <name>.full.srt. Returns (kept, dropped). Safe to call twice."""
    full = srt.with_suffix(".full.srt")
    if not srt.exists():
        return 0, 0
    if not full.exists():
        full.write_text(srt.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
    blocks = _parse_srt(full.read_text(encoding="utf-8", errors="replace"))
    frames = subtitle_frames(ffmpeg, clip, tuple(strip) if strip else STRIP)
    if not frames:                       # couldn't analyse: keep everything
        return len(blocks), 0
    kept, dropped = [], 0
    for a, b, timing, text in blocks:
        inside = [rows for t, rows in frames if a - 0.25 <= t <= b + 0.25]
        if not inside:                   # very short line: use the nearest sample
            inside = [min(frames, key=lambda f: abs(f[0] - (a + b) / 2))[1]]
        game = sum(r >= min_rows for r in inside) / len(inside) >= share
        if game:
            dropped += 1
        else:
            kept.append(f"{len(kept) + 1}\n{timing}\n{text}")
    srt.write_text("\n\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    return len(kept), dropped
