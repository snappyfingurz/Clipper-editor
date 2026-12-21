#!/usr/bin/env python3
"""recorder.py — record the stream into a rolling buffer of 60-second chunks.

    streamlink ... -O  |  ffmpeg -c copy -f segment ... buffer/%Y%m%d-%H%M%S.ts

* Every finished chunk is logged to buffer/index.jsonl with its real UTC start
  time and exact duration (ffprobe), so chat timestamps can be mapped to video.
* Each continuous broadcast is a "session". When the stream goes offline the
  session ends; the next one gets a new id, so a clip never spans the gap.
* Chunks older than keep_minutes are deleted, unless a clip "hold" written by
  the detector/cutter (buffer/holds/*.json) still needs them.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from common import (append_jsonl, buffer_chunks, holds_dir, live_url, load_config, platform,
                    read_jsonl, run_main, setup_logging, utc_iso, utc_stamp)


def probe_duration(ffprobe: str, path: Path) -> float | None:
    """Exact duration of a chunk in seconds (None if unreadable)."""
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip())
    except (ValueError, subprocess.SubprocessError, OSError):
        return None


# ---------------------------------------------------------------- cleanup ---
def active_holds(cfg: dict, now: float, log=None) -> list[float]:
    """Earliest-needed times from hold files; stale holds are removed."""
    out = []
    max_age = cfg["buffer"]["max_hold_minutes"] * 60
    for f in holds_dir(cfg).glob("*.json"):
        try:
            h = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if now - h.get("created", now) > max_age:
            f.unlink(missing_ok=True)
            if log:
                log.info("stale hold removed: %s", f.name)
            continue
        out.append(h["from"])
    return out


def cleanup(cfg: dict, now: float, log, current_file: str | None = None) -> int:
    """Delete chunks that are too old and not needed by any pending clip.

    Returns how many files were deleted. Safe to call any time.
    """
    bdir = cfg["paths"]["buffer_dir"]
    keep_s = cfg["buffer"]["keep_minutes"] * 60
    holds = active_holds(cfg, now, log)
    protect_from = min(holds) if holds else float("inf")
    deleted = 0
    indexed = set()
    for c in read_jsonl(bdir / "index.jsonl"):
        if c.get("type") != "chunk":
            continue
        indexed.add(c["file"])
        end = c["start"] + c["duration"]
        path = bdir / c["file"]
        if path.exists() and end < now - keep_s and end < protect_from:
            try:
                path.unlink()
                deleted += 1
                log.info("chunk deleted %s (ended %s)", c["file"], utc_iso(end))
            except OSError as e:          # Windows: file still open by a cutter
                log.info("chunk delete deferred %s (%s)", c["file"], e)
    # orphans: .ts files never indexed (e.g. left behind by a crash)
    for p in bdir.glob("*.ts"):
        if p.name in indexed or p.name == current_file:
            continue
        if p.stat().st_mtime < now - keep_s and p.stat().st_mtime < protect_from:
            try:
                p.unlink()
                deleted += 1
                log.info("orphan chunk deleted %s", p.name)
            except OSError:
                pass
    compact_index(cfg, now)
    return deleted


def compact_index(cfg: dict, now: float) -> None:
    """Keep index.jsonl small: drop chunk lines whose file is gone (>1 h old)."""
    idx = cfg["paths"]["buffer_dir"] / "index.jsonl"
    rows = read_jsonl(idx)
    if len(rows) < 500:
        return
    bdir = cfg["paths"]["buffer_dir"]
    keep = [r for r in rows if r.get("type") != "chunk" or (bdir / r["file"]).exists()
            or r["start"] > now - 3600]
    keep = [r for r in keep if r.get("type") == "chunk" or r.get("start", now) > now - 86400 * 2]
    tmp = idx.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in keep), encoding="utf-8")
    os.replace(tmp, idx)


# --------------------------------------------------------------- recorder ---
class Recorder:
    def __init__(self, cfg: dict, log):
        self.cfg, self.log = cfg, log
        self.bdir = cfg["paths"]["buffer_dir"]
        self.index = self.bdir / "index.jsonl"
        self.procs: list[subprocess.Popen] = []
        self.stop = threading.Event()
        self.current_file = None

    def _last_session_end(self) -> float | None:
        ends = [e["start"] for e in read_jsonl(self.index) if e.get("type") == "session_end"]
        return ends[-1] if ends else None

    def start_pipeline(self):
        c, t = self.cfg, self.cfg["tools"]
        url = live_url(c)
        extra = ["--twitch-disable-ads"] if platform(c) == "twitch" else []   # Twitch-only option
        sl_cmd = [t["streamlink"], *extra, "--retry-streams", "30",
                  "--retry-open", "999", "--loglevel", "info", url, c["stream"]["quality"], "-O"]
        ff_cmd = [t["ffmpeg"], "-hide_banner", "-loglevel", "warning", "-i", "pipe:0",
                  "-map", "0", "-c", "copy", "-f", "segment",
                  "-segment_time", str(c["buffer"]["segment_seconds"]),
                  "-reset_timestamps", "1", "-strftime", "1",
                  str(self.bdir / "%Y%m%d-%H%M%S.ts")]
        logs = c["paths"]["logs_dir"]
        self.sl_err = open(logs / "streamlink.log", "a", encoding="utf-8")
        self.ff_err = open(logs / "ffmpeg-recorder.log", "a", encoding="utf-8")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        sl = subprocess.Popen(sl_cmd, stdout=subprocess.PIPE, stderr=self.sl_err, creationflags=flags)
        ff = subprocess.Popen(ff_cmd, stdin=sl.stdout, stderr=self.ff_err,
                              stdout=subprocess.DEVNULL, creationflags=flags)
        sl.stdout.close()  # ffmpeg owns the pipe now
        self.procs = [sl, ff]
        return sl, ff

    def kill_pipeline(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        self.procs = []

    def finish_chunk(self, name: str, detected: float, session: str, prev_end: float | None):
        """Probe a completed chunk and append it to the index. Returns its end time."""
        dur = probe_duration(self.cfg["tools"]["ffprobe"], self.bdir / name)
        if not dur:
            self.log.info("chunk %s unreadable, skipped", name)
            return prev_end
        # Continue exactly from the previous chunk unless the stream stalled.
        start = prev_end if prev_end is not None and abs(detected - prev_end) < 3 else detected
        append_jsonl(self.index, {"type": "chunk", "file": name, "start": round(start, 3),
                                  "duration": round(dur, 3), "session": session})
        return start + dur

    def run_session(self):
        """One streamlink+ffmpeg run = one broadcast session (or one wait for it)."""
        before = {p.name for p in self.bdir.glob("*.ts")}
        sl, ff = self.start_pipeline()
        session = None
        known: list[tuple[str, float]] = []   # (file, detected time) in order
        prev_end = None
        last_clean = 0.0
        while not self.stop.is_set():
            now = time.time()
            new = sorted(p.name for p in self.bdir.glob("*.ts") if p.name not in before
                         and p.name not in {k for k, _ in known})
            for name in new:
                if session is None:
                    session = utc_stamp(now)
                    last_end = self._last_session_end()
                    gap = round(now - last_end) if last_end else None
                    append_jsonl(self.index, {"type": "session_start", "session": session,
                                              "start": now, "gap_seconds": gap})
                    self.log.info("WENT LIVE — session %s%s", session,
                                  f" (offline gap {gap}s)" if gap else "")
                if known:  # previous chunk is now complete
                    prev_end = self.finish_chunk(known[-1][0], known[-1][1], session, prev_end)
                known.append((name, now))
                self.current_file = name
            if now - last_clean > 30:
                cleanup(self.cfg, now, self.log, self.current_file)
                last_clean = now
            if ff.poll() is not None:
                break
            time.sleep(0.5)
        self.kill_pipeline()
        if known:
            prev_end = self.finish_chunk(known[-1][0], known[-1][1], session, prev_end)
        if session:
            append_jsonl(self.index, {"type": "session_end", "session": session,
                                      "start": prev_end or time.time()})
            self.log.info("WENT OFFLINE — session %s ended", session)
        self.current_file = None
        for f in (self.sl_err, self.ff_err):
            f.close()

    def run(self):
        self.log.info("recorder started for %s (waiting for the stream if offline)", live_url(self.cfg))
        while not self.stop.is_set():
            t0 = time.time()
            self.run_session()
            if not self.stop.is_set():
                time.sleep(5 if time.time() - t0 > 60 else 30)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Record the stream into a rolling buffer")
    ap.add_argument("--config")
    ap.add_argument("--minutes", type=float, help="stop after this many minutes (testing)")
    args = ap.parse_args()
    cfg = load_config(args.config)
    log = setup_logging("recorder", cfg)
    rec = Recorder(cfg, log)

    def stop(*_):
        rec.stop.set()
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)
    if args.minutes:
        threading.Timer(args.minutes * 60, stop).start()
    try:
        rec.run()
    finally:
        rec.kill_pipeline()
        log.info("recorder stopped")


if __name__ == "__main__":
    run_main(main, "recorder")
