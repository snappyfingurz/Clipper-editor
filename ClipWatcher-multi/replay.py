#!/usr/bin/env python3
"""replay.py — rerun detection on a saved chat log (no video) to tune settings.

    python replay.py chat.jsonl
    python replay.py chat.jsonl --percentile 95 --multiplier 3 --min-reactors 6
    python replay.py chat.jsonl --detail      # also print every bin of each spike

Prints a minute-by-minute timeline, the clips/hour this setting would produce,
each moment with its dominant reaction and top messages, and which setting to
change if you get too many or too few.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter

from common import load_config
from detector import Detector

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # emoji on Windows consoles

TARGET = (1.0, 3.0)  # clips per hour we aim for


def hms(ms):
    return time.strftime("%H:%M:%S", time.gmtime(ms / 1000))


def main():
    ap = argparse.ArgumentParser(description="Offline tuning on a saved chat log")
    ap.add_argument("chat_log")
    ap.add_argument("--config")
    ap.add_argument("--percentile", type=float)
    ap.add_argument("--multiplier", type=float)
    ap.add_argument("--min-reactors", type=int)
    ap.add_argument("--end-ratio", type=float)
    ap.add_argument("--warmup", type=float, help="warm-up minutes")
    ap.add_argument("--max-per-hour", type=int)
    ap.add_argument("--detail", action="store_true", help="print each bin inside spikes")
    a = ap.parse_args()

    cfg = load_config(a.config)
    d = cfg["detect"]
    for arg, key in (("percentile", "percentile"), ("multiplier", "multiplier"),
                     ("min_reactors", "min_reactors"), ("end_ratio", "end_ratio"),
                     ("warmup", "warmup_minutes")):
        if getattr(a, arg) is not None:
            d[key] = getattr(a, arg)
    if a.max_per_hour is not None:
        cfg["limits"]["max_clips_per_hour"] = a.max_per_hour

    msgs = []
    with open(a.chat_log, encoding="utf-8") as f:
        for line in f:
            try:
                msgs.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    msgs.sort(key=lambda m: m["ts"])
    if not msgs:
        sys.exit("empty chat log")

    events = []
    det = Detector(cfg, on_event=lambda k, e: events.append((k, e)), record_timeline=True)
    for m in msgs:
        det.close_until(m["ts"])
        det.add(m)
    det.flush()
    tl = det.timeline

    # ---------------------------------------------------------- timeline ---
    print(f"settings: percentile={d['percentile']} multiplier={d['multiplier']} "
          f"min_reactors={d['min_reactors']} end_ratio={d['end_ratio']} "
          f"warmup={d['warmup_minutes']}m  max/hour={cfg['limits']['max_clips_per_hour']}")
    print(f"messages: {len(msgs)}   span: {hms(msgs[0]['ts'])} - {hms(msgs[-1]['ts'])} UTC\n")
    print("TIMELINE  one row = 1 minute, one char = 5 s bin")
    print("  . quiet   - : = busier   H hot bin   # inside spike   p paused (raid/gift)   w warm-up")
    print("  * = a clip starts in this minute,  x = moment skipped by rate limits\n")
    starts = {m["start_ms"] // 60000: "*" for m in det.moments}
    for m in det.rejected:
        starts.setdefault(m["start_ms"] // 60000, "x")
    rows = {}
    for b in tl:
        rows.setdefault(b["t"] // 60000, []).append(b)
    for minute in sorted(rows):
        bins = rows[minute]
        chars = ""
        for b in bins:
            if b["paused"]:
                c = "p"
            elif b["spike"] or b["hot"]:
                c = "#" if b["spike"] else "H"
            elif b["warm"]:
                c = "w"
            else:
                ref = max(b["pct"], 1)
                r = b["score"] / ref
                c = "." if r < 0.4 else "-" if r < 0.7 else ":" if r < 1 else "="
            chars += c
        mx = max(b["score"] for b in bins)
        flag = starts.get(minute, " ")
        print(f"{hms(minute * 60000)[:5]} {flag} {chars:<12} max {mx:6.1f}  "
              f"median {bins[-1]['median']:5.1f}  p{d['percentile']:g} {bins[-1]['pct']:5.1f}")

    # ------------------------------------------------------------ moments ---
    live_ms = msgs[-1]["ts"] - msgs[0]["ts"] - d["warmup_minutes"] * 60_000
    hours = max(live_ms / 3_600_000, 1 / 60)
    rate = len(det.moments) / hours
    print(f"\nMOMENTS: {len(det.moments)} clips in {hours:.2f} h after warm-up "
          f"= {rate:.1f} clips/hour   ({len(det.rejected)} more skipped by rate limits)\n")
    for i, m in enumerate(det.moments + det.rejected, 1):
        tag = "CLIP" if "rejected" not in m else f"skip: {m['rejected']}"
        dur = (m["end_ms"] - m["start_ms"]) / 1000
        print(f"{i:2d}. {hms(m['start_ms'])} UTC  {dur:4.0f}s  [{tag}]  dominant={m['dominant']}  "
              f"peak={m['peak_score']}  hot={m['hot_seconds']:g}s  reactors={m['unique_reactors']}"
              f"/{m['unique_chatters_10m']}  final={m['final_score']}")
        print("      top: " + " | ".join(f"{t['text']} ×{t['count']}" for t in m["top_messages"]))
        if a.detail:
            for b in tl:
                if m["start_ms"] - 20000 <= b["t"] < m["end_ms"] + 20000:
                    print(f"        {hms(b['t'])} score={b['score']:6.1f} reactors={b['reactors']:3d}"
                          f"{'  HOT' if b['hot'] else ''}{'  spike' if b['spike'] else ''}")

    # ------------------------------------------------------- tuning hints ---
    print("\nTUNING")
    eligible = [b for b in tl if not b["paused"] and not b["warm"] and not b["spike"]]
    near = Counter()
    for b in eligible:
        rules = {"percentile": b["score"] >= b["pct"],
                 "multiplier": b["score"] >= d["multiplier"] * b["median"],
                 "min_reactors": b["reactors"] >= d["min_reactors"]}
        failed = [k for k, ok in rules.items() if not ok]
        if len(failed) == 1:
            near[failed[0]] += 1
    if rate > TARGET[1]:
        print(f"  {rate:.1f}/h is MORE than the {TARGET[1]:g}/h target. Make it stricter:")
        rs = sorted(m["unique_reactors"] for m in det.moments)
        if rs:
            print(f"   - raise --min-reactors (clips had {rs[0]}..{rs[-1]} reactors; try {rs[len(rs)//3]})")
        print(f"   - or raise --multiplier to {d['multiplier'] + 1:g}, or --percentile to 98/99")
        print("   - or lower max_clips_per_hour in config.toml")
    elif rate < TARGET[0]:
        print(f"  {rate:.1f}/h is LESS than the {TARGET[0]:g}/h target. Loosen the rule that blocks most:")
        if near:
            for k, n in near.most_common():
                hint = {"percentile": f"--percentile {max(90, d['percentile'] - 2):g}",
                        "multiplier": f"--multiplier {max(2, d['multiplier'] - 1):g}",
                        "min_reactors": f"--min-reactors {max(3, d['min_reactors'] - 2)}"}[k]
                print(f"   - {n} bins missed only on {k}: try {hint}")
        else:
            print("   - no near misses; chat may simply have been calm. Try --percentile 95 --multiplier 3")
    else:
        print(f"  {rate:.1f}/h is inside the {TARGET[0]:g}-{TARGET[1]:g}/h target. Keep these settings.")


if __name__ == "__main__":
    main()
