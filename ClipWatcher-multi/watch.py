#!/usr/bin/env python3
"""watch.py — start recorder, chat reader, detector and cutter; keep them alive.

    python watch.py                 # run until Ctrl-C
    python watch.py --minutes 10    # run for 10 minutes (end-to-end test)

Any process that crashes is restarted (with back-off). Ctrl-C stops everything,
including streamlink/ffmpeg. Each process logs to logs/<name>.log; uncaught
errors also land in logs/<name>.stderr.log. watch.sh / watch.bat call this.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time

from common import ROOT, disable_quickedit, keep_awake, live_url, load_config, platform, setup_logging

PROCS = ["recorder", "chat", "detector", "cutter"]


def preflight(cfg, log) -> bool:
    try:
        platform(cfg)
    except ValueError as e:
        log.info("CONFIG ERROR: %s", e)
        return False
    ok = True
    t = cfg["tools"]
    for key in ("streamlink", "ffmpeg", "ffprobe"):
        if not shutil.which(t[key]):
            log.info("MISSING %s (%s). Windows: run setup.ps1   macOS: brew install %s   "
                     "Linux: apt install %s", key, t[key], key if key != "ffprobe" else "ffmpeg",
                     key if key != "ffprobe" else "ffmpeg")
            ok = False
    if cfg["clip"]["captions"]:
        from cutter import caption_engine
        eng = caption_engine(cfg)
        if eng:
            log.info("captions: %s", "whisper.cpp" if eng == "cpp" else
                     f"OpenAI whisper ({t.get('openai_whisper_model', 'small.en')})")
        else:
            log.info("no whisper found — clips will be made WITHOUT captions "
                     "(run setup.ps1 or: pip install openai-whisper)")
    return ok


def kill_tree(p: subprocess.Popen):
    if p.poll() is not None:
        return
    if os.name == "nt":   # also kills streamlink/ffmpeg started by the recorder
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        p.terminate()


def main():
    ap = argparse.ArgumentParser(description="Run the whole clip watcher")
    ap.add_argument("--config")
    ap.add_argument("--minutes", type=float, help="stop after N minutes")
    args = ap.parse_args()
    disable_quickedit()
    keep_awake()             # Modern Standby laptops pause everything when the screen goes off
    cfg_path = args.config or str(ROOT / "config.toml")
    cfg = load_config(cfg_path)
    log = setup_logging("watch", cfg)
    if not preflight(cfg, log):
        sys.exit(1)

    procs_to_run = PROCS + (["av"] if cfg.get("av", {}).get("enabled") else [])
    if cfg.get("events", {}).get("enabled"):
        from events import what_works
        snd, scr, notes = what_works(cfg)
        for n in notes:
            log.info(n)
        if snd or scr:
            procs_to_run.append("events")
    logs = cfg["paths"]["logs_dir"]
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    procs: dict[str, subprocess.Popen] = {}
    errs = {}
    backoff = {n: 5 for n in procs_to_run}
    started = {}

    def start(name):
        errs[name] = open(logs / f"{name}.stderr.log", "a", encoding="utf-8")
        procs[name] = subprocess.Popen([sys.executable, str(ROOT / f"{name}.py"), "--config", cfg_path],
                                       stderr=errs[name], env=env, cwd=str(ROOT),
                                       # Windows: own group so we can send CTRL_BREAK for a clean stop
                                       creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        started[name] = time.time()
        log.info("started %s (pid %d)", name, procs[name].pid)

    stopping = {"v": False}

    def stop(*_):
        stopping["v"] = True
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)

    log.info("clip watcher starting for %s — Ctrl-C to stop", live_url(cfg))
    for n in procs_to_run:
        start(n)
    t_end = time.time() + args.minutes * 60 if args.minutes else None
    next_disk = 0
    try:
        while not stopping["v"]:
            if t_end and time.time() > t_end:
                log.info("time limit reached")
                break
            for n, p in list(procs.items()):
                code = p.poll()
                if code is not None and not stopping["v"]:
                    if time.time() - started[n] > 300:
                        backoff[n] = 5           # it ran fine for a while
                    log.info("%s exited with code %s — restarting in %ds", n, code, backoff[n])
                    time.sleep(backoff[n])
                    backoff[n] = min(backoff[n] * 2, 300)
                    errs[n].close()
                    start(n)
            if time.time() > next_disk:
                buf = cfg["paths"]["buffer_dir"]
                size = sum(f.stat().st_size for f in buf.glob("*.ts")) / 1e9
                free = shutil.disk_usage(buf).free / 1e9
                log.info("disk: buffer %.2f GB, %.1f GB free", size, free)
                if free < 5:
                    log.info("WARNING: less than 5 GB free disk space")
                next_disk = time.time() + 900
            time.sleep(1)
    finally:
        log.info("stopping all processes…")
        for p in procs.values():
            if p.poll() is None:
                if os.name == "nt":
                    try:
                        p.send_signal(signal.CTRL_BREAK_EVENT)
                    except (OSError, ValueError):
                        pass
                else:
                    p.send_signal(signal.SIGINT)
        deadline = time.time() + 15
        for p in procs.values():
            try:
                p.wait(timeout=max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                pass
        for p in procs.values():
            kill_tree(p)
        log.info("all stopped")


if __name__ == "__main__":
    main()
