#!/usr/bin/env python3
"""av.py — "watch" the stream itself and queue clips when the video or audio spikes.

For channels whose chat is too small to show reactions. For every finished
60-second chunk in buffer/ it measures, once per second:
  * webcam activity: how much the picture inside the [av] cam box changes
    (people getting up, dancing, leaning into the camera, playing to the cam)
  * loudness: RMS level of the audio (laughing, screaming, music)
Each is compared with this stream's own rolling baseline. A run of "hot"
seconds becomes a moment in queue/, exactly like detector.py's, so cutter.py
cuts it. Moments that overlap one chat already found are skipped.

    python av.py --config channels/laurenhamdenn/config.toml           # live (watch.py runs it)
    python av.py --config channels/laurenhamdenn/config.toml --scan    # test on the current buffer
Uses only ffmpeg + the standard library.
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import statistics
import subprocess
import tempfile
import time
from collections import deque
from pathlib import Path

from common import (buffer_chunks, holds_dir, load_config, read_jsonl, run_main, setup_logging,
                    utc_iso, write_json_atomic)


# ------------------------------------------------------------ measuring ----
def measure_chunk(cfg: dict, path: Path) -> list[tuple[float, float, float]]:
    """[(seconds_into_chunk, cam_motion, loudness_db), ...] one entry per second."""
    a = cfg["av"]
    x, y, w, h = a["cam_box"]
    fps = a.get("sample_fps", 4)
    with tempfile.TemporaryDirectory() as td:
        # relative output names + cwd: avoids Windows "C:" escaping inside filter strings
        fc = (f"[0:v]fps={fps},crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},scale=96:-2,format=gray,"
              f"tblend=all_mode=difference,signalstats,"
              f"metadata=print:key=lavfi.signalstats.YAVG:file=motion.txt;"
              f"[0:a]aresample=16000,asetnsamples=n=16000:p=0,astats=metadata=1:reset=1,"
              f"ametadata=print:key=lavfi.astats.Overall.RMS_level:file=audio.txt")
        r = subprocess.run([cfg["tools"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-threads", "2",
                            "-i", str(path), "-filter_complex", fc, "-f", "null", "-"],
                           cwd=td, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg analysis failed: {r.stderr[-400:]}")
        motion = parse_meta(Path(td) / "motion.txt")
        audio = parse_meta(Path(td) / "audio.txt")
    t0 = min([t for t, _ in motion[:1] + audio[:1]] or [0.0])
    per_s_m: dict[int, list] = {}
    for t, v in motion:
        per_s_m.setdefault(int(t - t0), []).append(v)
    per_s_a = {int(t - t0): v for t, v in audio}
    out = []
    for s in sorted(per_s_m):
        m = statistics.fmean(per_s_m[s])
        db = per_s_a.get(s, -90.0)
        out.append((float(s), m, max(db, -90.0)))
    return out


def parse_meta(p: Path) -> list[tuple[float, float]]:
    """ffmpeg metadata=print output -> [(pts_time, value)]."""
    if not p.exists():
        return []
    out, t = [], None
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.search(r"pts_time:([-\d.]+)", line)
        if m:
            t = float(m.group(1))
        elif "=" in line and t is not None:
            v = line.split("=", 1)[1].strip()
            try:
                out.append((t, float(v)))
            except ValueError:
                out.append((t, -90.0))      # "-inf" for silence
    return out


# ------------------------------------------------------------- detecting ----
class Baseline:
    def __init__(self, seconds: int):
        self.q, self.s, self.n = deque(), [], seconds

    def add(self, v):
        self.q.append(v)
        bisect.insort(self.s, v)
        if len(self.q) > self.n:
            old = self.q.popleft()
            del self.s[bisect.bisect_left(self.s, old)]

    def pct(self, p):
        return self.s[min(len(self.s) - 1, int(p / 100 * len(self.s)))] if self.s else 0.0

    def median(self):
        return statistics.median(self.s) if self.s else 0.0


class AVDetector:
    """Feed one (epoch_second, motion, db) at a time, in order."""

    def __init__(self, cfg, on_moment):
        a = cfg["av"]
        self.a, self.on_moment = a, on_moment
        hist = int(a.get("history_minutes", 20) * 60)
        self.bm, self.ba = Baseline(hist), Baseline(hist)
        self.run = None
        self.last_t = None

    def reset(self):
        self.flush()
        self.last_t = None

    def hot(self, m, db):
        a = self.a
        if len(self.bm.s) < a.get("warmup_seconds", 120):
            return False, False, 0.0
        med_m = max(self.bm.median(), 0.3)
        hot_m = m >= self.bm.pct(a.get("percentile", 95)) and m >= a.get("motion_multiplier", 2.5) * med_m
        hot_a = db >= self.ba.pct(a.get("percentile", 95)) and db >= self.ba.median() + a.get("loud_db", 8)
        strength = max(m / med_m / a.get("motion_multiplier", 2.5),
                       1 + (db - self.ba.median() - a.get("loud_db", 8)) / 10 if hot_a else 0)
        return hot_m, hot_a, strength

    def feed(self, t, m, db):
        if self.last_t is not None and t - self.last_t > 5:
            self.flush()                     # gap in the video: don't join across it
        self.last_t = t
        hot_m, hot_a, strength = self.hot(m, db)
        if hot_m or hot_a:
            if self.run is None:
                self.run = {"start": t, "last": t, "hot": 0, "motion": 0, "loud": 0,
                            "peak": 0.0, "peak_t": t}
            r = self.run
            r["last"], r["hot"] = t, r["hot"] + 1
            r["motion"] += hot_m
            r["loud"] += hot_a
            if strength > r["peak"]:
                r["peak"], r["peak_t"] = strength, t
        else:
            self.bm.add(m)                   # only calm seconds teach the baseline
            self.ba.add(db)
            if self.run and t - self.run["last"] > self.a.get("merge_gap_seconds", 10):
                self.flush()

    def flush(self):
        r, self.run = self.run, None
        if r and r["hot"] >= self.a.get("min_hot_seconds", 3):
            self.on_moment(r)


# ------------------------------------------------------------------ main ----
def overlaps_existing(cfg, a_ms, b_ms) -> bool:
    """True if a moment already queued/cut (from chat) covers this time."""
    q = cfg["paths"]["queue_dir"]
    pad = 15_000
    for d in (q, q / "done"):
        for f in d.glob("*.json"):
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if m.get("start_ms", 0) - pad < b_ms and m.get("end_ms", 0) + pad > a_ms:
                return True
    return False


def make_moment(cfg, r, chat_log: Path) -> dict:
    """Turn a run (video times) into a queue moment cutter.py understands.
    cutter subtracts stream_delay (meant for chat), so add it back here."""
    d = cfg["stream"]["stream_delay"]
    start, end = r["start"] + d, r["last"] + 1 + d
    hot_s = r["hot"]
    kinds = {"motion": r["motion"], "loud": r["loud"]}
    # what chat said around then, for index.md
    lo, hi = (r["start"] + d - 5) * 1000, (r["last"] + d + 20) * 1000
    msgs = [m["text"] for m in read_jsonl(chat_log)[-3000:]
            if m.get("type") == "msg" and lo <= m.get("ts", 0) <= hi]
    return {
        "id": f"{int(r['start'] * 1000)}", "source": "video",
        "start_ms": int(start * 1000), "end_ms": int(end * 1000),
        "peak_ms": int((r["peak_t"] + d) * 1000),
        "peak_score": round(r["peak"], 2), "hot_seconds": hot_s,
        "unique_reactors": 0, "unique_chatters_10m": 0,
        "final_score": round(r["peak"] * hot_s * 10, 1),
        # peak 1 = just over the threshold; cutter uses this (x3 = chat scale) for clip length
        "intensity": round(r["peak"] * 3, 2),
        "pre_seconds": cfg["av"].get("pre_seconds", 8),   # video knows when it starts: short run-up
        "dominant": "cam" if r["motion"] >= r["loud"] else "loud",
        "groups": kinds, "top_messages": [{"text": t[:80], "count": 1} for t in msgs[:5]],
        "hold_id": f"av-{int(r['start'] * 1000)}",
        "video_start": r["start"], "video_end": r["last"] + 1,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    ap.add_argument("--scan", action="store_true", help="analyse the current buffer, print, queue nothing")
    args = ap.parse_args()
    cfg = load_config(args.config)
    log = setup_logging("av", cfg)
    p = cfg["paths"]
    a = cfg["av"]
    recent = deque()                         # start times of queued moments (hourly cap)
    last_end = {"t": 0.0}

    def on_moment(r):
        m = make_moment(cfg, r, p["chat_log"])
        what = f"{utc_iso(r['start'])} {r['hot']}s hot (cam {r['motion']}s, loud {r['loud']}s) peak={r['peak']:.2f}"
        if args.scan:
            log.info("MOMENT %s", what)
            found.append(m)
            return
        while recent and recent[0] < r["start"] - 3600:
            recent.popleft()
        if len(recent) >= a.get("max_clips_per_hour", 8):
            log.info("video moment skipped (hourly cap) %s", what)
            return
        if r["start"] < last_end["t"] + a.get("cooldown_seconds", 45):
            log.info("video moment skipped (cooldown) %s", what)
            return
        if overlaps_existing(cfg, m["start_ms"], m["end_ms"]):
            log.info("video moment skipped (chat already clipped it) %s", what)
            return
        write_json_atomic(holds_dir(cfg) / f"{m['hold_id']}.json",
                          {"from": r["start"] - a.get("pre_seconds", 12) - 10, "created": time.time()})
        write_json_atomic(p["queue_dir"] / f"{m['id']}.json", m)
        recent.append(r["start"])
        last_end["t"] = r["last"]
        log.info("VIDEO MOMENT queued %s", what)

    found: list = []
    det = AVDetector(cfg, on_moment)
    done: set = set()
    session = None
    if args.scan:
        chunks = buffer_chunks(cfg)
        log.info("scanning %d chunks", len(chunks))
    else:
        # start with the newest few minutes so the baseline isn't empty
        chunks = []
        done = {c["file"] for c in buffer_chunks(cfg)[:-3]}
        log.info("video watcher running (cam box %s)", a["cam_box"])
    while True:
        if not args.scan:
            chunks = [c for c in buffer_chunks(cfg) if c["file"] not in done]
        for c in chunks:
            done.add(c["file"])
            if c["session"] != session:
                det.reset()
                session = c["session"]
            try:
                secs = measure_chunk(cfg, p["buffer_dir"] / c["file"])
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                log.info("could not analyse %s: %s", c["file"], e)
                continue
            for s, m, db in secs:
                if s < c["duration"]:
                    det.feed(c["start"] + s, m, db)
        if args.scan:
            det.flush()
            log.info("baseline: cam median %.2f p%d %.2f | loudness median %.1f dB p%d %.1f dB",
                     det.bm.median(), a.get("percentile", 95), det.bm.pct(a.get("percentile", 95)),
                     det.ba.median(), a.get("percentile", 95), det.ba.pct(a.get("percentile", 95)))
            log.info("%d moments", len(found))
            return
        time.sleep(10)


if __name__ == "__main__":
    run_main(main, "av")
