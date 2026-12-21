#!/usr/bin/env python3
"""Live tests on your PC (needs internet + Twitch). About 16 minutes total.

    python tests\\live_tests.py               # picks a popular live channel
    python tests\\live_tests.py --channel xqc

  1. chat:      60 s of chat from a live channel -> check timestamps
  2. recording: 3 minutes of video -> check chunks + buffer index
  3. cutter:    cut + caption a clip from that recording, check duration/start
  4. end-to-end: watch.py for 10 minutes, show the logs

Everything runs in tests/live_run/ so your real buffer/clips are untouched.
A copy of all output is saved to tests/live_results.txt.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from common import load_config  # noqa: E402

RUN = ROOT / "tests" / "live_run"
OUT = ROOT / "tests" / "live_results.txt"
CANDIDATES = ["lacy", "kaicenat", "xqc", "jynxzi", "caseoh_", "ishowspeed", "zackrawrr",
              "summit1g", "tarik", "hasanabi", "ibai", "auronplay", "eslcs", "riotgames"]
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
outf = open(OUT, "w", encoding="utf-8")


def say(*a):
    s = " ".join(str(x) for x in a)
    # File first: on Windows, print() blocks while the console is paused (e.g. a click
    # put it in Select mode), and the results file should never wait on that.
    outf.write(s + "\n")
    outf.flush()
    print(s, flush=True)


def sh(cmd, timeout=None):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, cwd=str(ROOT))
    return r.returncode, r.stdout + r.stderr


def is_live(sl, ch):
    try:
        code, out = sh([sl, "--json", f"twitch.tv/{ch}"], timeout=40)
        return '"streams"' in out and '"best"' in out
    except subprocess.TimeoutExpired:
        return False


def tail_logs(names, n=40):
    for name in names:
        p = RUN / "logs" / f"{name}.log"
        if p.exists():
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            say(f"--- logs/{name}.log (last {min(n, len(lines))} lines)")
            for line in lines[-n:]:
                say("   " + line)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel")
    ap.add_argument("--skip-e2e", action="store_true")
    a = ap.parse_args()
    base = load_config(ROOT / "config.toml")
    sl = base["tools"]["streamlink"]

    if RUN.exists():
        shutil.rmtree(RUN, ignore_errors=True)
    RUN.mkdir(parents=True)
    say(f"Live tests started {time.strftime('%Y-%m-%d %H:%M:%S')}")

    ch = a.channel
    if not ch:
        say("Looking for a live channel…")
        for c in CANDIDATES:
            if is_live(sl, c):
                ch = c
                break
    if not ch:
        say("No candidate channel is live right now. Rerun with --channel <some live channel>.")
        return 1
    say(f"Using live channel: {ch}\n")

    # config for the test run: same settings, own folders, chosen channel
    cfg_text = (ROOT / "config.toml").read_text(encoding="utf-8")
    cfg_text = re.sub(r'^channel = ".*?"', f'channel = "{ch}"', cfg_text, flags=re.M)
    for key in ("whisper_cli", "whisper_model"):   # keep tools pointing at the real folder
        cfg_text = re.sub(rf'^{key} = "(?!\w:)(.*?)"',
                          lambda m: f'{key} = "{(ROOT / m.group(1)).as_posix()}"', cfg_text, flags=re.M)
    # the 10-min warm-up would swallow the whole 10-min end-to-end run; use 2 min here
    cfg_text = re.sub(r"^warmup_minutes = \S+", "warmup_minutes = 2", cfg_text, flags=re.M)
    (RUN / "config.toml").write_text(cfg_text, encoding="utf-8")
    cfgp = str(RUN / "config.toml")
    results = {}

    # ---------------------------------------------------------- 1. chat ---
    say("=== TEST 1: chat (60 s)")
    sh([sys.executable, "chat.py", "--config", cfgp, "--seconds", "60"], timeout=120)
    rows = [json.loads(x) for x in (RUN / "chat.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    msgs = [r for r in rows if r["type"] == "msg"]
    now = time.time() * 1000
    skew = [abs(now - r["ts"]) / 1000 for r in msgs[-20:]]
    ordered = sum(1 for x, y in zip(msgs, msgs[1:]) if y["ts"] >= x["ts"]) / max(1, len(msgs) - 1)
    say(f"saved {len(msgs)} messages, {len(rows) - len(msgs)} other lines "
        f"({', '.join(sorted({r['type'] for r in rows}))})")
    for r in msgs[:3] + msgs[-3:]:
        say("   ", json.dumps(r, ensure_ascii=False)[:140])
    if msgs:
        say(f"first ts {time.strftime('%H:%M:%S', time.localtime(msgs[0]['ts']/1000))}, last ts "
            f"{time.strftime('%H:%M:%S', time.localtime(msgs[-1]['ts']/1000))}; "
            f"last-20 age {min(skew):.0f}-{max(skew):.0f}s; {ordered*100:.0f}% in time order")
    results["chat"] = len(msgs) > 20 and skew and max(skew) < 90 and ordered > 0.95
    say("PASS" if results["chat"] else "FAIL", "\n")

    # ----------------------------------------------------- 2. recording ---
    say("=== TEST 2: recording (3 min)")
    sh([sys.executable, "recorder.py", "--config", cfgp, "--minutes", "3.2"], timeout=400)
    idx = [json.loads(x) for x in (RUN / "buffer" / "index.jsonl").read_text().splitlines() if x.strip()]
    chunks = [e for e in idx if e["type"] == "chunk"]
    for e in idx:
        say("   ", json.dumps(e))
    gaps = [round(b["start"] - (a["start"] + a["duration"]), 2) for a, b in zip(chunks, chunks[1:])]
    total = sum(c["duration"] for c in chunks)
    files = sorted(p.name for p in (RUN / "buffer").glob("*.ts"))
    say(f"{len(chunks)} chunks, {total:.0f}s of video, gaps between chunks: {gaps}")
    say(f"files on disk: {files}")
    results["recording"] = total > 150 and all(abs(g) < 1 for g in gaps)
    say("PASS" if results["recording"] else "FAIL", "\n")

    # -------------------------------------------------------- 3. cutter ---
    say("=== TEST 3: cutter + captions")
    t0 = time.time()
    code, out = sh([sys.executable, "tests/test_cutter.py", cfgp], timeout=1800)
    for line in out.splitlines():
        if not re.match(r"^\d{4}-\d\d-\d\d ", line):
            say("   " + line)
    say(f"(took {time.time() - t0:.0f}s)")
    results["cutter"] = code == 0
    say("PASS" if code == 0 else "FAIL", "\n")

    # --------------------------------------------------- 4. end-to-end ---
    if not a.skip_e2e:
        say("=== TEST 4: end-to-end — watch.py for 10 minutes")
        shutil.rmtree(RUN / "buffer", ignore_errors=True)
        (RUN / "chat.jsonl").unlink(missing_ok=True)
        sh([sys.executable, "watch.py", "--config", cfgp, "--minutes", "10"], timeout=900)
        tail_logs(["watch", "recorder", "chat", "detector", "cutter"])
        n = len(list((RUN / "buffer").glob("*.ts")))
        say(f"buffer chunks on disk at the end: {n}")
        results["end-to-end"] = n > 0 and (RUN / "logs" / "detector.log").exists()
        say("PASS" if results["end-to-end"] else "FAIL", "\n")

    say("=== SUMMARY: " + "  ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in results.items()))
    say(f"Clips from the test are in {RUN / 'clips'}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
