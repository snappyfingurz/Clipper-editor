#!/usr/bin/env python3
"""cutter.py — turn queued moments into finished clips.

For each queue/<id>.json written by detector.py:
  1. work out the video window (chat time shifted back by stream_delay)
  2. wait until the buffer has video past the end of the window
  3. concat the needed chunks and re-encode a frame-accurate cut
  4. caption it with whisper-cli and burn the captions in
  5. optionally make a 1080x1920 vertical version
  6. write <clip>.json metadata and refresh clips/index.md (report.py)
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

from common import (buffer_chunks, channel_name, channel_url, holds_dir, load_config, platform,
                    read_jsonl, run_main, video_codec_args, setup_logging, utc_iso, utc_stamp,
                    write_json_atomic)


class NotReady(Exception):
    """The buffer doesn't have the video yet."""


# ----------------------------------------------------------------- window ---
DEFAULT_TIERS = [  # (worth up to, seconds before the reaction, longest clip)
    {"up_to": 20, "pre": 6, "max": 20},      # a quick laugh / one-liner
    {"up_to": 60, "pre": 10, "max": 40},     # a proper bit
    {"up_to": 150, "pre": 15, "max": 60},    # a big moment
    {"up_to": 1e9, "pre": 20, "max": 90},    # chat / stream going off for minutes
]


def moment_worth(m: dict) -> float:
    """Seconds of hot reaction, boosted (x2 max) or cut (x0.7 min) by how far above
    normal it went. A 10 s reaction at 6x normal counts like 20 s at 3x."""
    intensity = m.get("intensity", 3.0)
    return m.get("hot_seconds", 10) * min(2.0, max(0.7, intensity / 3))


def clip_shape(cfg: dict, m: dict) -> tuple[float, float]:
    """(pre-roll seconds, longest clip seconds) for this moment."""
    c = cfg["clip"]
    if c.get("adaptive_length", True):
        w = moment_worth(m)
        tiers = sorted(c.get("tiers") or DEFAULT_TIERS, key=lambda t: t["up_to"])
        t = next((t for t in tiers if w <= t["up_to"]), tiers[-1])
        pre, longest = t["pre"], t["max"]
    else:
        pre, longest = c["pre_seconds"], c["max_seconds"]
    return m.get("pre_seconds", pre), m.get("max_seconds", longest)


def plan_ranges(cfg: dict, m: dict) -> list[tuple[float, float]]:
    """Video time ranges (UTC epoch seconds) to keep for this moment.
    Short moments get short clips; only big, long ones run long."""
    c = cfg["clip"]
    d = cfg["stream"]["stream_delay"]
    start, end, peak = m["start_ms"] / 1000 - d, m["end_ms"] / 1000 - d, m["peak_ms"] / 1000 - d
    pre, longest = clip_shape(cfg, m)
    a, b = start - pre, end + c["post_seconds"]
    if b - a < c["min_seconds"]:
        b = a + c["min_seconds"]
    if b - a <= longest:
        return [(a, b)]
    # longer than allowed: keep the part around the peak (a bit more after it,
    # since the reaction keeps going), never earlier than the pre-roll
    p0 = max(a, peak - longest * 0.4)
    p1 = p0 + longest
    if p1 > b:
        p0, p1 = b - longest, b
    return [(p0, p1)]


def stream_id_for(cfg: dict, session: str) -> str:
    """Group sessions split by short drop-outs (< 30 min) into one 'stream'."""
    starts = [e for e in read_jsonl(cfg["paths"]["buffer_dir"] / "index.jsonl")
              if e.get("type") == "session_start"]
    sid = session
    for e in starts:
        if e.get("gap_seconds") is None or e["gap_seconds"] > 1800:
            sid = e["session"]
        if e["session"] == session:
            return sid
    return session


def locate(cfg: dict, ranges, waited: float):
    """Pick the chunks for each range from ONE session. Raises NotReady."""
    chunks = buffer_chunks(cfg)
    anchor = ranges[-1][0] + 1 if len(ranges) > 1 else (ranges[0][0] + ranges[0][1]) / 2
    sess = None
    for c in chunks:                     # session that holds the middle/peak
        if c["start"] <= anchor < c["start"] + c["duration"]:
            sess = c["session"]
    if sess is None:
        # maybe the video simply isn't there yet
        if not chunks or chunks[-1]["start"] + chunks[-1]["duration"] < anchor:
            raise NotReady("waiting for video")
        before = [c for c in chunks if c["start"] <= anchor]
        if not before:
            raise RuntimeError("video for this moment was already deleted")
        sess = before[-1]["session"]
    sc = [c for c in chunks if c["session"] == sess]
    s_first, s_last = sc[0]["start"], sc[-1]["start"] + sc[-1]["duration"]
    ended = any(e.get("type") == "session_end" and e["session"] == sess
                for e in read_jsonl(cfg["paths"]["buffer_dir"] / "index.jsonl"))
    need_end = ranges[-1][1]
    if s_last < need_end and not ended and waited < cfg["clip"]["wait_for_video_seconds"]:
        raise NotReady(f"buffer ends {need_end - s_last:.0f}s too early")
    out = []
    for a, b in ranges:                  # never cross into another broadcast
        a, b = max(a, s_first), min(b, s_last)
        if b - a < 1:
            continue
        use = [c for c in sc if c["start"] < b and c["start"] + c["duration"] > a]
        out.append((a, b, use))
    if not out:
        raise RuntimeError("no video covers this moment")
    return sess, out


# --------------------------------------------------------------- ffmpeg ----
def run(cmd, log, cwd=None, timeout=1800):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        log.info("command failed: %s\n%s", " ".join(map(str, cmd))[:300], r.stderr[-1500:])
        raise RuntimeError(f"{Path(cmd[0]).name} failed (exit {r.returncode})")
    return r


def probe(cfg, path: Path) -> float:
    r = subprocess.run([cfg["tools"]["ffprobe"], "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def cut_piece(cfg, log, a, b, chunks, out: Path, bdir: Path):
    """Frame-accurate re-encoded cut of [a, b] from a list of chunks."""
    lst = out.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{(bdir / c['file']).as_posix()}'\n" for c in chunks),
                   encoding="utf-8")
    c = cfg["clip"]
    cmd = [cfg["tools"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
           "-f", "concat", "-safe", "0", "-i", str(lst),
           "-ss", f"{a - chunks[0]['start']:.3f}", "-t", f"{b - a:.3f}",
           "-map", "0:v:0", "-map", "0:a:0?",
           *video_codec_args(cfg), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", c["audio_bitrate"], "-movflags", "+faststart", str(out)]
    try:
        run(cmd, log)
    finally:
        lst.unlink(missing_ok=True)


def caption_style(cfg, vertical: bool) -> str:
    # libass sizes are relative to a 288-pixel-high canvas
    c = cfg["clip"]
    font = c["caption_font"]
    if vertical:
        size, margin = c.get("caption_size_vertical", 10), c.get("caption_margin_vertical", 70)
    else:
        size, margin = c.get("caption_size", 13), c.get("caption_margin", 16)
    # thin black outline + soft shadow: readable on any background without a big box
    return (f"FontName={font},FontSize={size},Bold=1,PrimaryColour=&H00FFFFFF,"
            f"OutlineColour=&H00000000,BackColour=&H80000000,BorderStyle=1,Outline=1.2,Shadow=0.8,"
            f"Alignment=2,MarginV={margin},MarginL=20,MarginR=20")


def caption_engine(cfg) -> str | None:
    """'cpp' (whisper.cpp's whisper-cli), 'openai' (pip install openai-whisper) or None."""
    t = cfg["tools"]
    want = t.get("caption_engine", "auto")
    cpp_ok = bool(shutil.which(t["whisper_cli"]) or Path(t["whisper_cli"]).exists()) \
        and Path(t["whisper_model"]).exists()
    import importlib.util
    oa_ok = importlib.util.find_spec("whisper") is not None
    if want in ("auto", "cpp") and cpp_ok:
        return "cpp"
    if want in ("auto", "openai") and oa_ok:
        return "openai"
    return None


def make_captions(cfg, log, clip: Path) -> Path | None:
    """Speech -> <clip>.srt with whisper.cpp or OpenAI whisper. None if neither is installed."""
    t = cfg["tools"]
    engine = caption_engine(cfg)
    if not engine:
        log.info("captions skipped: no whisper found (run setup.ps1 or pip install openai-whisper)")
        return None
    wav = clip.with_suffix(".wav")
    try:
        # whisper needs 16 kHz mono WAV, not MP4
        run([t["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip),
             "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)], log)
        if engine == "cpp":
            run([t["whisper_cli"], "-m", t["whisper_model"], "-f", str(wav), "-osrt",
                 "-of", str(clip.with_suffix("")), "-t", str(t.get("whisper_threads", 4)),
                 "-ml", str(cfg["clip"].get("caption_max_line", 32)), "-sow"], log, timeout=3600)
        else:
            import sys
            run([sys.executable, "-m", "whisper", str(wav), "--model", t.get("openai_whisper_model", "small.en"),
                 "--output_format", "srt", "--output_dir", str(clip.parent), "--fp16", "False",
                 "--word_timestamps", "True", "--max_line_width", str(cfg["clip"].get("caption_max_line", 32)), "--max_line_count", "2", "--verbose", "False",
                 "--threads", str(t.get("whisper_threads", 4))], log, timeout=3600)
    finally:
        wav.unlink(missing_ok=True)       # temporary WAV
    srt = clip.with_suffix(".srt")
    if srt.exists() and srt.stat().st_size > 0:
        log.info("captions made with %s", "whisper.cpp" if engine == "cpp" else "OpenAI whisper")
        if cfg["clip"].get("captions_streamer_only", True):
            # drop lines spoken by game characters (game subtitles on screen); full text -> .full.srt
            from voicefilter import filter_srt
            try:
                kept, dropped = filter_srt(t["ffmpeg"], clip, srt, strip=cfg["clip"].get("game_subtitle_box"))
                log.info("captions: kept %d streamer lines, dropped %d in-game lines", kept, dropped)
                if kept == 0:
                    return None          # only game dialogue: no captions to burn in
            except (OSError, subprocess.SubprocessError) as e:
                log.info("in-game dialogue filter skipped: %s", e)
        return srt
    return None


def vertical_filter(cfg) -> str:
    """1080x1920 filter. layout "center": middle of the frame. layout "split": the
    webcam (clip.cam_box, else av.cam_box) blown up on top, gameplay underneath."""
    c = cfg["clip"]
    box = c.get("cam_box") or cfg.get("av", {}).get("cam_box")
    if c.get("vertical_layout", "center") != "split" or not box:
        return "crop=ih*9/16:ih:(iw-ih*9/16)/2:0,scale=1080:1920:flags=lanczos,setsar=1"
    x, y, w, h = box
    cam_h = int(round(1920 * c.get("split_cam_share", 0.6) / 2)) * 2
    game_h = 1920 - cam_h
    ar_cam, ar_game = 1080 / cam_h, 1080 / game_h
    fx = c.get("cam_focus_x", 0.5)      # 0 = left edge of the cam, 1 = right edge
    # cam: cut the box out, then trim its sides to the target shape around cam_focus_x
    cam = (f"crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},"
           f"crop='min(iw,ih*{ar_cam:.4f})':'min(ih,iw/{ar_cam:.4f})':"
           f"'(iw-min(iw,ih*{ar_cam:.4f}))*{fx}':'(ih-min(ih,iw/{ar_cam:.4f}))/2',"
           f"scale=1080:{cam_h}:flags=lanczos")
    # gameplay: the part of the frame beside the cam (so the cam isn't shown twice),
    # trimmed to the target shape around its centre
    gx0, gx1 = (0.0, x) if x + w / 2 > 0.5 else (x + w, 1.0)
    if gx1 - gx0 < 0.3:                  # cam is too wide to leave a side strip: use the whole frame
        gx0, gx1 = 0.0, 1.0
    game = (f"crop=iw*{gx1 - gx0:.4f}:ih:iw*{gx0:.4f}:0,"
            f"crop='min(iw,ih*{ar_game:.4f})':'min(ih,iw/{ar_game:.4f})',"
            f"scale=1080:{game_h}:flags=lanczos")
    return f"split[a][b];[a]{cam}[cam];[b]{game}[game];[cam][game]vstack,setsar=1"


def cam_enlarge_filter(cfg) -> str | None:
    """Widescreen: cut the webcam out, enlarge it to clip.cam_width of the frame and
    lay it back over the same corner (covering the small original), inset slightly."""
    c = cfg["clip"]
    box = c.get("cam_box") or cfg.get("av", {}).get("cam_box")
    if not box:
        return None
    x, y, w, h = box
    f = c.get("cam_width", 0.42) / w            # how much bigger
    m = c.get("cam_inset", 0.015)
    right = x + w / 2 > 0.5
    ox = f"main_w-overlay_w-main_w*{m}" if right else f"main_w*{m}"
    oy = f"main_h*{m}" if y + h / 2 < 0.5 else f"main_h-overlay_h-main_h*{m}"
    return (f"split[main][c];"
            f"[c]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},scale=trunc(iw*{f:.4f}/2)*2:-2:flags=lanczos,"
            f"pad=iw+6:ih+6:3:3:color=black[cam];"
            # black out the old small cam so no sliver of it shows around the big one
            f"[main]drawbox=x=iw*{x}:y=ih*{y}:w=iw*{w}:h=ih*{h}:color=black:t=fill[bg];"
            f"[bg][cam]overlay=x='{ox}':y='{oy}'")


def render(cfg, log, clip: Path, srt: Path | None, vertical: bool) -> Path:
    """<clip>_captioned.mp4 or <clip>_vertical.mp4 (captions burned in if we have them)."""
    out = clip.with_name(clip.stem + ("_vertical.mp4" if vertical else "_captioned.mp4"))
    vf = []
    if vertical:
        vf.append(vertical_filter(cfg))
    elif cfg["clip"].get("cam_enlarge"):
        f = cam_enlarge_filter(cfg)
        if f:
            vf.append(f)
    if srt:
        # relative file name + cwd avoids Windows "C:" escaping problems in the filter
        vf.append(f"subtitles={srt.name}:force_style='{caption_style(cfg, vertical)}'")
    c = cfg["clip"]
    run([cfg["tools"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", "-i", clip.name,
         "-vf", ",".join(vf) or "null", *video_codec_args(cfg),
         "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", out.name],
        log, cwd=str(clip.parent))
    return out


# ------------------------------------------------------------------- main ---
def process(cfg, log, m: dict, waited: float) -> Path:
    bdir, cdir = cfg["paths"]["buffer_dir"], cfg["paths"]["clips_dir"]
    ranges = plan_ranges(cfg, m)
    sess, pieces = locate(cfg, ranges, waited)
    name = f"{utc_stamp(m['start_ms'] / 1000)}_{int(m['final_score'])}"
    clip = cdir / f"{name}.mp4"
    tmpdir = cdir / ".work"
    tmpdir.mkdir(exist_ok=True)
    parts = []
    for i, (a, b, chunks) in enumerate(pieces):
        part = tmpdir / f"{name}_part{i}.mp4"
        cut_piece(cfg, log, a, b, chunks, part, bdir)
        parts.append(part)
    if len(parts) == 1:
        shutil.move(str(parts[0]), clip)
    else:                                # join the run-up and the peak section
        lst = tmpdir / f"{name}.join.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        run([cfg["tools"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
             "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(clip)], log)
        for p in parts + [lst]:
            p.unlink(missing_ok=True)
    dur = probe(cfg, clip)
    log.info("clip cut %s (%.1fs, %d piece%s)", clip.name, dur, len(parts), "s" * (len(parts) > 1))

    # the buffer isn't needed any more once the raw clip exists
    (holds_dir(cfg) / f"{m.get('hold_id', '')}.json").unlink(missing_ok=True)

    files = {"clip": clip.name}
    srt = make_captions(cfg, log, clip) if cfg["clip"]["captions"] else None
    if srt:
        files["srt"] = srt.name
    if srt or cfg["clip"].get("cam_enlarge"):   # Lauren's bigger cam lives in the captioned version
        files["captioned"] = render(cfg, log, clip, srt, vertical=False).name
    if cfg["clip"]["vertical"]:
        files["vertical"] = render(cfg, log, clip, srt, vertical=True).name
    meta = dict(m)
    meta.update({
        "name": name, "files": files, "duration": round(dur, 2), "session": sess,
        "stream_id": stream_id_for(cfg, sess),
        "video_ranges": [[round(a, 3), round(b, 3)] for a, b, _ in pieces],
        "channel": channel_name(cfg), "channel_url": channel_url(cfg), "platform": platform(cfg),
        "stream_date": time.strftime("%Y-%m-%d", time.gmtime(m["start_ms"] / 1000)),
    })
    write_json_atomic(cdir / f"{name}.json", meta)
    log.info("CLIP SAVED %s  %s  dominant=%s  final=%.1f  files=%s", name,
             utc_iso(m["start_ms"] / 1000), m["dominant"], m["final_score"], ",".join(files))
    import report
    report.update(cfg, log)
    return clip


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Cut queued moments into clips")
    ap.add_argument("--config")
    ap.add_argument("--once", action="store_true", help="process the queue once and exit")
    args = ap.parse_args()
    cfg = load_config(args.config)
    log = setup_logging("cutter", cfg)
    q = cfg["paths"]["queue_dir"]
    (q / "done").mkdir(exist_ok=True)
    (q / "failed").mkdir(exist_ok=True)
    first_seen: dict[str, float] = {}
    log.info("cutter running; watching %s", q)
    while True:
        jobs = sorted(q.glob("*.json"))
        for job in jobs:
            m = json.loads(job.read_text(encoding="utf-8"))
            waited = time.time() - first_seen.setdefault(job.name, time.time())
            try:
                process(cfg, log, m, waited)
                shutil.move(str(job), q / "done" / job.name)
            except NotReady as e:
                if int(waited) % 30 == 0:
                    log.info("moment %s: %s", job.stem, e)
            except Exception as e:  # noqa: BLE001 — keep going with other clips
                log.exception("moment %s failed: %s", job.stem, e)
                (holds_dir(cfg) / f"{m.get('hold_id', '')}.json").unlink(missing_ok=True)
                shutil.move(str(job), q / "failed" / job.name)
        if args.once and not any(q.glob("*.json")):
            break
        if args.once and all(time.time() - first_seen.get(j.name, 0) > 600 for j in q.glob("*.json")):
            break
        time.sleep(2)


if __name__ == "__main__":
    run_main(main, "cutter")
