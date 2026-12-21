#!/usr/bin/env python3
"""Cut one clip from an already-recorded buffer and verify it.

    python tests/test_cutter.py [path/to/config.toml]

Picks a moment ~25 s into the first recorded session, cuts it, captions it
(whisper if installed, otherwise a stand-in .srt so the burn-in is still
tested), then checks with ffprobe: the duration, and that the clip's first
frame is the same picture as the buffer at the requested start time.
"""
import json
import logging
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cutter  # noqa: E402
from common import buffer_chunks, holds_dir, load_config, setup_logging, utc_iso  # noqa: E402

cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
# this test checks cutting/rendering; the test clip may be all game dialogue, which the
# streamer-only caption filter would (correctly) empty, so keep every line here
cfg["clip"]["captions_streamer_only"] = False
log = setup_logging("test-cutter", cfg)
ff, fp = cfg["tools"]["ffmpeg"], cfg["tools"]["ffprobe"]
chunks = buffer_chunks(cfg)
sess = chunks[0]["session"]
sc = [c for c in chunks if c["session"] == sess]
S = sc[0]["start"]
print(f"buffer: {len(sc)} chunks in session {sess}, "
      f"{sc[-1]['start'] + sc[-1]['duration'] - S:.1f}s of video from {utc_iso(S)}")

# Requested video start a = S + 23.4 s. Work backwards to chat times.
want_a = S + 23.4
d, pre = cfg["stream"]["stream_delay"], cfg["clip"]["pre_seconds"]
spike_start = want_a + pre + d
m = {"id": "test", "start_ms": int(spike_start * 1000), "end_ms": int((spike_start + 10) * 1000),
     "peak_ms": int((spike_start + 5) * 1000), "peak_score": 80.0, "hot_seconds": 10.0,
     "unique_reactors": 40, "unique_chatters_10m": 300, "final_score": 107.0,
     "dominant": "laugh", "groups": {"laugh": 50},
     "top_messages": [{"text": "KEKW", "count": 30}, {"text": "LMAOOO", "count": 12}],
     "hold_id": "spike-test", "pre_seconds": pre, "max_seconds": 120}
(holds_dir(cfg) / "spike-test.json").write_text(json.dumps({"from": want_a - 10, "created": 0}))

# no whisper? use a stand-in caption file so the burn-in step is still exercised
if not cutter.caption_engine(cfg):
    def fake_captions(cfg, log, clip):
        srt = clip.with_suffix(".srt")
        srt.write_text("1\n00:00:01,000 --> 00:00:20,000\nNO WAY HE JUST DID THAT\n\n"
                       "2\n00:00:20,000 --> 00:00:44,000\nchat is going crazy right now\n\n",
                       encoding="utf-8")
        print("(whisper not installed here: using a stand-in .srt to test the burn-in)")
        return srt
    cutter.make_captions = fake_captions

clip = cutter.process(cfg, log, m, waited=0)
meta = json.loads(clip.with_suffix(".json").read_text())
a, b = meta["video_ranges"][0]
expected = b - a


def dur(p):
    return float(subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of",
                                 "default=nw=1:nk=1", str(p)], capture_output=True, text=True).stdout)


def frame(src_args, out):
    subprocess.run([ff, "-v", "error", "-y", *src_args, "-frames:v", "1", "-vf",
                    "scale=480:270", "-f", "rawvideo", "-pix_fmt", "gray", str(out)], check=True)
    return Path(out).read_bytes()


def diff(x, y):
    return sum(abs(p - q) for p, q in zip(x, y)) / len(x)


# first frame of the clip vs. the buffer decoded at exactly (a - S) +/- 1 frame
lst = clip.parent / "_check.txt"
lst.write_text("".join(f"file '{(cfg['paths']['buffer_dir'] / c['file']).as_posix()}'\n" for c in sc))
clip_f = frame(["-i", str(clip)], "/tmp/_c.raw" if sys.platform != "win32" else "_c.raw")
fps = 30.0
scores = {}
for k in (-2, -1, 0, 1, 2):
    off = a - S + k / fps
    src = frame(["-f", "concat", "-safe", "0", "-i", str(lst), "-ss", f"{off:.4f}"],
                "/tmp/_s.raw" if sys.platform != "win32" else "_s.raw")
    scores[k] = diff(clip_f, src)
lst.unlink()
for f in ("/tmp/_c.raw", "/tmp/_s.raw", "_c.raw", "_s.raw"):
    Path(f).unlink(missing_ok=True)
best = min(scores, key=scores.get)

print(f"\nclip: {clip.name}")
for k, v in meta["files"].items():
    p = clip.parent / v
    if p.suffix == ".mp4":
        print(f"  {k:10s} {v:40s} {dur(p):6.2f}s")
print(f"requested window: {utc_iso(a)} + {expected:.2f}s")
print("first-frame difference vs buffer at offset (frames): " +
      "  ".join(f"{k:+d}:{v:.2f}" for k, v in scores.items()))
ok = True
for name, cond in [("duration matches window (±0.1 s)", abs(dur(clip) - expected) < 0.1),
                   ("first frame == buffer frame at requested start", best == 0 and scores[0] < 3),
                   ("captioned + vertical versions made", {"captioned", "vertical"} <= set(meta["files"])),
                   ("hold released after cut", not (holds_dir(cfg) / "spike-test.json").exists()),
                   ("credit .txt written", clip.with_suffix(".txt").exists()),
                   ("index.md written", (clip.parent / "index.md").exists()),
                   ("no temp WAV left", not clip.with_suffix(".wav").exists())]:
    print(f"{'PASS' if cond else 'FAIL'}  {name}")
    ok &= cond
sys.exit(0 if ok else 1)
