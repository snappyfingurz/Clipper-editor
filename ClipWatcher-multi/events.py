#!/usr/bin/env python3
"""events.py — clip moments from what HAPPENS on stream, not just what chat says.

Two signals, both optional ([events] sound / screen):
  sound   the streamer (or anyone) laughing or screaming, from a sound classifier
          (sound_events.py). A loud explosion no longer counts like a scream.
  screen  game events read off the screen (screen_events.py), for any game: big banners
          ("VICTORY", "YOU DIED", "FAILED"...), money/score jumps, HUD icons lighting up

Live: watch.py runs this beside the recorder when [events] enabled = true. Every finished
60-second chunk in buffer/ is analysed; a moment goes to queue/ for cutter.py, unless chat
already clipped that time (like av.py).
Ended streams: vod_clips.py uses window_summary() to check its best candidates and rank
the ones with real laughing / screaming / game events higher.

    python events.py --config <cfg> --scan     # analyse what's in buffer/ now, print moments
"""
from __future__ import annotations

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import argparse
import time
from collections import deque

from common import (buffer_chunks, holds_dir, load_config, read_jsonl, run_main, setup_logging,
                    utc_iso, write_json_atomic)


def settings(cfg: dict) -> dict:
    e = cfg.get("events", {})
    return {"sound": e.get("sound", True), "screen": e.get("screen", True),
            "laugh_min": float(e.get("laugh_min", 0.35)), "scream_min": float(e.get("scream_min", 0.35)),
            "music_min": float(e.get("music_min", 0.5)), "min_seconds": int(e.get("min_seconds", 2)),
            "merge_gap": float(e.get("merge_gap_seconds", 4)), "pre_event": float(e.get("pre_event_seconds", 12)),
            "max_per_hour": int(e.get("max_clips_per_hour", 8)), "cooldown": float(e.get("cooldown_seconds", 45))}


def what_works(cfg: dict) -> tuple[bool, bool, list[str]]:
    """(sound usable, screen usable, reasons for anything switched on but not usable)."""
    import screen_events
    import sound_events
    s = settings(cfg)
    notes = []
    snd = scr = False
    if s["sound"]:
        why = sound_events.available(cfg)
        snd = why is None
        if why:
            notes.append(f"laugh/scream detection off: {why}")
    if s["screen"]:
        why = screen_events.available()
        scr = why is None
        if why:
            notes.append(f"on-screen events off: {why}")
    return snd, scr, notes


# ------------------------------------------------------------- detection ----
class EventDetector:
    """Feed one second at a time, in order: feed(t, sound, events). t is any clock in seconds
    (UTC epoch live, seconds into the video for ended streams). Calls on_moment(run) with
    {start, end, peak_t, laugh, scream, music, events, score, dominant} (times on t's clock)."""

    def __init__(self, cfg: dict, on_moment):
        self.s, self.on_moment = settings(cfg), on_moment
        self.cur = None
        self.last_t = None

    def _new(self, t):
        return {"start": t, "end": t + 1, "last_active": t, "laugh": 0, "scream": 0, "music": 0,
                "secs": 0, "probs": 0.0, "events": [], "peak_t": t, "peak": 0.0}

    def feed(self, t: float, sound: dict | None, events: list[dict] | None = None):
        s = self.s
        if self.last_t is not None and t - self.last_t > 5:
            self.flush()                                  # gap in the video: don't join across it
        self.last_t = t
        sound = sound or {}
        laugh = sound.get("laugh", 0) >= s["laugh_min"]
        scream = sound.get("scream", 0) >= s["scream_min"]
        active = laugh or scream or bool(events)
        if self.cur and active and t - self.cur["last_active"] > s["merge_gap"]:
            self.flush()
        if not active:
            if self.cur:
                self.cur["secs"] += 1
                self.cur["music"] += sound.get("music", 0) >= s["music_min"]
                if t - self.cur["last_active"] > s["merge_gap"]:
                    self.flush()
            return
        if self.cur is None:
            self.cur = self._new(t)
        c = self.cur
        c["last_active"], c["end"] = t, t + 1
        c["secs"] += 1
        c["music"] += sound.get("music", 0) >= s["music_min"]
        strength = 0.0
        if laugh or scream:
            c["laugh"] += laugh
            c["scream"] += scream
            p = max(sound.get("laugh", 0), sound.get("scream", 0))
            c["probs"] += p
            strength = p
        for e in events or []:
            c["events"].append(e)
            c["start"] = min(c["start"], e["t"] - s["pre_event"])    # show what led up to it
            strength = max(strength, e["weight"])
        if strength > c["peak"]:
            c["peak"], c["peak_t"] = strength, t

    def flush(self):
        c, self.cur = self.cur, None
        if not c:
            return
        weights = sum(e["weight"] for e in c["events"])
        if c["laugh"] + c["scream"] < self.s["min_seconds"] and not c["events"]:
            return
        c["score"] = round(10 * c["probs"] + 30 * weights, 1)
        if weights and weights >= c["probs"] / 2:
            from screen_events import is_fail
            bad = any(e["kind"] in ("text", "banner") and is_fail(str(e["what"])) for e in c["events"])
            c["dominant"] = "agitated" if bad else "wow"
        else:
            c["dominant"] = "laugh" if c["laugh"] >= c["scream"] else "agitated"
        c["music_share"] = round(c["music"] / max(1, c["secs"]), 2)
        self.on_moment(c)


def describe(run: dict) -> str:
    bits = []
    if run["laugh"]:
        bits.append(f"{run['laugh']}s laughing")
    if run["scream"]:
        bits.append(f"{run['scream']}s screaming")
    for e in run["events"]:
        if e["kind"] in ("counter", "money"):
            bits.append(f"counter {'+' if e['what'] > 0 else '-'}{abs(e['what']):,}")
        elif e["kind"] in ("text", "banner"):
            bits.append(f'"{str(e["what"]).upper()}" on screen')
        else:
            bits.append(f"{e['what']} lit up")
    if run.get("music_share", 0) >= 0.5:
        bits.append(f"music {run['music_share']:.0%} of it")
    return ", ".join(bits)


# --------------------------------------------------------- analysing video ----
def analyze_span(cfg: dict, video_src: str, start: float | None = None, dur: float | None = None,
                 video_headers: list[str] | None = None, audio_src: str | None = None,
                 audio_headers: list[str] | None = None, watcher=None, use=(True, True)):
    """(per-second sound list, screen events) for a file or URL (or a part of it).
    Times are seconds from `start`."""
    import screen_events
    import sound_events
    sound = []
    evs = []
    if use[0]:
        sound = sound_events.analyze(cfg, audio_src or video_src, start, dur,
                                     audio_headers if audio_src else video_headers)
    if use[1]:
        evs = screen_events.analyze(cfg, video_src, start, dur, video_headers, watcher)
    return sound, evs


def run_detector(cfg: dict, sound: list[dict], evs: list[dict], t0: float = 0.0, det=None,
                 seconds: int | None = None) -> list[dict]:
    """Feed analysed seconds (+ t0) through an EventDetector; returns the moments found."""
    found = []
    d = det or EventDetector(cfg, found.append)
    by_sec: dict[int, list] = {}
    for e in evs:
        by_sec.setdefault(int(e["t"]), []).append({**e, "t": e["t"] + t0})
    n = seconds if seconds is not None else max([len(sound)] + [k + 1 for k in by_sec])
    for s in range(n):
        d.feed(t0 + s, sound[s] if s < len(sound) else None, by_sec.get(s))
    if det is None:
        d.flush()
    return found


def window_summary(cfg: dict, sound: list[dict], evs: list[dict]) -> dict:
    """How eventful a candidate clip is: {laugh, scream, events, music_share, strength}.
    strength ~ 1 per 3 s of clear laughing/screaming + each game event's weight."""
    s = settings(cfg)
    laugh = sum(1 for x in sound if x.get("laugh", 0) >= s["laugh_min"])
    scream = sum(1 for x in sound if x.get("scream", 0) >= s["scream_min"])
    probs = sum(max(x.get("laugh", 0), x.get("scream", 0)) for x in sound
                if x.get("laugh", 0) >= s["laugh_min"] or x.get("scream", 0) >= s["scream_min"])
    music = sum(1 for x in sound if x.get("music", 0) >= s["music_min"]) / max(1, len(sound))
    weights = sum(e["weight"] for e in evs)
    return {"laugh": laugh, "scream": scream, "events": evs, "music_share": round(music, 2),
            "strength": round(probs / 3 + weights, 2)}


# ------------------------------------------------------------------- live ----
def make_moment(cfg: dict, run: dict, chat_log) -> dict:
    """A live run (UTC epoch times) -> a queue moment for cutter.py (which subtracts
    stream_delay, meant for chat, so it's added back here)."""
    d = cfg["stream"]["stream_delay"]
    start, end = run["start"] + d, run["end"] + d
    lo, hi = (run["start"] + d - 5) * 1000, (run["end"] + d + 20) * 1000
    msgs = [m["text"] for m in read_jsonl(chat_log)[-3000:]
            if m.get("type") == "msg" and lo <= m.get("ts", 0) <= hi]
    hot = run["laugh"] + run["scream"] + 5 * len(run["events"])
    return {
        "id": f"ev{int(run['start'] * 1000)}", "source": "events",
        "start_ms": int(start * 1000), "end_ms": int(end * 1000), "peak_ms": int((run["peak_t"] + d) * 1000),
        "peak_score": round(run["peak"], 2), "hot_seconds": hot,
        "unique_reactors": 0, "unique_chatters_10m": 0, "final_score": run["score"],
        "intensity": round(3 + min(3.0, run["score"] / 30), 2), "pre_seconds": 6,
        "dominant": run["dominant"],
        "groups": {"laugh": run["laugh"], "scream": run["scream"], "game": len(run["events"])},
        "events": [{k: e[k] for k in ("kind", "what", "weight")} for e in run["events"]],
        "event_summary": describe(run), "music_share": run["music_share"],
        "top_messages": [{"text": t[:80], "count": 1} for t in msgs[:5]],
        "hold_id": f"ev-{int(run['start'] * 1000)}",
    }


def main():
    import subprocess

    import av
    import screen_events
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    ap.add_argument("--scan", action="store_true", help="analyse the current buffer, print, queue nothing")
    args = ap.parse_args()
    cfg = load_config(args.config)
    log = setup_logging("events", cfg)
    p, s = cfg["paths"], settings(cfg)
    snd, scr, notes = what_works(cfg)
    for n in notes:
        log.info(n)
    if not (snd or scr):
        log.info("nothing to do: neither laugh/scream detection nor on-screen events can run")
        if args.scan:
            return
        while True:                                # stay up so watch.py doesn't restart-loop
            time.sleep(3600)
    log.info("events watcher running (laugh/scream %s, on-screen %s)", "on" if snd else "off",
             "on" if scr else "off")
    recent: deque = deque()
    last_end = {"t": 0.0}
    found: list = []

    def on_moment(run):
        m = make_moment(cfg, run, p["chat_log"])
        what = f"{utc_iso(run['start'])} {describe(run)} score={run['score']}"
        if args.scan:
            log.info("MOMENT %s", what)
            found.append(m)
            return
        while recent and recent[0] < run["start"] - 3600:
            recent.popleft()
        if len(recent) >= s["max_per_hour"]:
            log.info("event moment skipped (hourly cap) %s", what)
        elif run["start"] < last_end["t"] + s["cooldown"]:
            log.info("event moment skipped (cooldown) %s", what)
        elif av.overlaps_existing(cfg, m["start_ms"], m["end_ms"]):
            log.info("event moment skipped (already clipped) %s", what)
        else:
            write_json_atomic(holds_dir(cfg) / f"{m['hold_id']}.json",
                              {"from": run["start"] - 20, "created": time.time()})
            write_json_atomic(p["queue_dir"] / f"{m['id']}.json", m)
            recent.append(run["start"])
            last_end["t"] = run["end"]
            log.info("EVENT MOMENT queued %s", what)

    det = EventDetector(cfg, on_moment)
    watcher = screen_events.ScreenWatcher(cfg) if scr else None
    session = None
    done = set() if args.scan else {c["file"] for c in buffer_chunks(cfg)[:-1]}
    while True:
        chunks = [c for c in buffer_chunks(cfg) if c["file"] not in done]
        for c in chunks:
            done.add(c["file"])
            if c["session"] != session:
                det.flush()
                det.last_t = None
                if watcher:
                    watcher.reset()
                session = c["session"]
            t0 = time.time()
            try:
                sound, evs = analyze_span(cfg, str(p["buffer_dir"] / c["file"]), watcher=watcher, use=(snd, scr))
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                log.info("could not analyse %s: %s", c["file"], e)
                continue
            run_detector(cfg, sound, evs, c["start"], det, seconds=int(c["duration"]))
            if time.time() - t0 > c["duration"] * 0.8:
                log.info("analysing %s took %.0fs for %.0fs of video: the PC is falling behind "
                         "(raise [events] ocr_every, or turn screen off)", c["file"], time.time() - t0, c["duration"])
        if args.scan:
            det.flush()
            log.info("%d moments", len(found))
            return
        time.sleep(5)


if __name__ == "__main__":
    run_main(main, "events")
