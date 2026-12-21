#!/usr/bin/env python3
"""Simulate 10 hours of 60-second chunks and check that disk use stays bounded
and that chunks needed by a pending clip ("hold") are not deleted.

    python tests/test_buffer.py
"""
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from common import append_jsonl, holds_dir, load_config  # noqa: E402
from recorder import cleanup  # noqa: E402

tmp = Path(tempfile.mkdtemp())
shutil.copy(ROOT / "config.toml", tmp / "config.toml")
cfg = load_config(tmp / "config.toml")
log = logging.getLogger("sim")
log.addHandler(logging.NullHandler())
bdir = cfg["paths"]["buffer_dir"]

CHUNK_MB = 60          # ~ a 60 s chunk of 1080p60 Twitch at ~8 Mbit/s
T0 = 1_795_550_400.0
max_files, held_ok, failed = 0, True, False
hold_from = None
for minute in range(600):                      # 10 hours
    now = T0 + (minute + 1) * 60
    name = f"chunk{minute:04d}.ts"
    (bdir / name).write_bytes(b"x" * 1024)     # tiny stand-in file
    append_jsonl(bdir / "index.jsonl", {"type": "chunk", "file": name,
                                        "start": T0 + minute * 60, "duration": 60.0, "session": "s"})
    if minute == 120:                          # a spike at minute 120 places a hold
        hold_from = T0 + 119 * 60
        (holds_dir(cfg) / "spike.json").write_text(json.dumps({"from": hold_from, "created": now}))
    if minute == 130:                          # clip cut 10 min later -> hold released
        (holds_dir(cfg) / "spike.json").unlink()
        hold_from = None
    if minute == 300:                          # a forgotten hold (cutter crashed)
        (holds_dir(cfg) / "stale.json").write_text(json.dumps({"from": T0, "created": now}))
    cleanup(cfg, now, log)
    files = list(bdir.glob("*.ts"))
    max_files = max(max_files, len(files))
    if hold_from and not (bdir / "chunk0119.ts").exists():
        held_ok = False

stale_gone = not (holds_dir(cfg) / "stale.json").exists()
final = len(list(bdir.glob("*.ts")))
rows = sum(1 for _ in open(bdir / "index.jsonl"))
print(f"simulated 600 chunks (10 h). files on disk now: {final}, max ever: {max_files}")
print(f"index.jsonl rows after compaction: {rows}")
print(f"normal peak disk use ≈ {16 * CHUNK_MB} MB (16 chunks x ~{CHUNK_MB} MB)")
for name, ok in [("buffer stays at ~16 chunks", final <= 17),
                 ("max while a clip held video was bounded (<= 50)", max_files <= 50),
                 ("held chunk 119 survived until the clip was cut", held_ok),
                 ("held chunk deleted after release", not (bdir / "chunk0119.ts").exists()),
                 ("stale hold expired after max_hold_minutes", stale_gone),
                 ("index.jsonl compacted", rows < 520)]:
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    failed |= not ok
shutil.rmtree(tmp)
sys.exit(1 if failed else 0)
