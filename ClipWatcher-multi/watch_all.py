#!/usr/bin/env python3
"""watch_all.py — run the clip watcher for every channel at once.

    python watch_all.py            # lacy (config.toml) + every channels/<name>/config.toml
    python watch_all.py lacy clix  # only these channels

Each channel runs its own watch.py with its own folder:
    lacy          -> clips\\, logs\\, buffer\\           (main config.toml)
    <name>        -> channels\\<name>\\clips\\, logs\\, buffer\\
Console lines are prefixed with the channel name. Ctrl-C stops everything.
A channel's watch.py that exits on its own is restarted.
"""
from __future__ import annotations

import os
import queue
import signal
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

from common import ROOT, disable_quickedit, keep_awake


def channel_of(cfg_path: Path) -> str:
    with open(cfg_path, "rb") as f:
        ch = tomllib.load(f).get("stream", {}).get("channel")
    return ch or cfg_path.parent.name


def is_enabled(cfg_path: Path) -> bool:
    """[stream] enabled = false switches a channel off (not recorded, clipped or shorted)."""
    with open(cfg_path, "rb") as f:
        return tomllib.load(f).get("stream", {}).get("enabled", True) is not False


def find_configs() -> list[tuple[str, Path]]:
    out = [(channel_of(ROOT / "config.toml"), ROOT / "config.toml")]
    for p in sorted((ROOT / "channels").glob("*/config.toml")):
        if is_enabled(p):
            out.append((channel_of(p), p))
    return out


def main():
    disable_quickedit()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    wanted = {a.lower() for a in sys.argv[1:]}
    configs = [(ch, p) for ch, p in find_configs() if not wanted or ch.lower() in wanted]
    if not configs:
        print("no matching channels; available:", ", ".join(ch for ch, _ in find_configs()))
        return 1
    if not wanted or "shorts" in wanted:
        # turns finished clips into vertical shorts in "ready to upload\<Streamer>\"
        configs.append(("shorts", None))
    width = max(len(ch) for ch, _ in configs)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    lines: queue.Queue = queue.Queue(maxsize=20000)
    procs: dict[str, subprocess.Popen] = {}
    stopping = threading.Event()

    def pump(ch, p):
        tag = f"[{ch:<{width}}] "
        for raw in p.stdout:
            try:   # never block the watcher if the console can't keep up; logs\ has everything
                lines.put_nowait(tag + raw.rstrip("\r\n"))
            except queue.Full:
                pass

    def start(ch, cfg):
        cmd = ([sys.executable, str(ROOT / "make_shorts.py"), "--watch"] if ch == "shorts"
               else [sys.executable, str(ROOT / "watch.py"), "--config", str(cfg)])
        p = subprocess.Popen(cmd,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(ROOT),
                             env=env, text=True, encoding="utf-8", errors="replace")
        procs[ch] = p
        threading.Thread(target=pump, args=(ch, p), daemon=True).start()

    def printer():
        while True:
            print(lines.get(), flush=True)

    threading.Thread(target=printer, daemon=True).start()
    # Ctrl-C reaches every watch.py in this console too; each stops its own processes
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: stopping.set())

    print(f"clip watcher for {', '.join(ch for ch, _ in configs)} — Ctrl-C to stop", flush=True)
    if keep_awake():
        print("keeping the PC and screen awake while this runs (lower the brightness if you like)",
              flush=True)
    for ch, cfg in configs:
        start(ch, cfg)
    backoff = {ch: 10 for ch, _ in configs}
    try:
        while not stopping.is_set():
            for ch, cfg in configs:
                if procs[ch].poll() is not None and not stopping.is_set():
                    lines.put(f"[{ch:<{width}}] watch.py exited — restarting in {backoff[ch]}s")
                    stopping.wait(backoff[ch])
                    backoff[ch] = min(backoff[ch] * 2, 300)
                    if not stopping.is_set():
                        start(ch, cfg)
            stopping.wait(1)
    finally:
        print("stopping all channels…", flush=True)
        deadline = time.time() + 30
        for p in procs.values():
            try:
                p.wait(timeout=max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
                else:
                    p.terminate()
        time.sleep(0.5)
        while not lines.empty():
            print(lines.get_nowait(), flush=True)
        print("all channels stopped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
