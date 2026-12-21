#!/usr/bin/env python3
"""Detector tests. Run from the project folder:  python tests/test_detector.py"""
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from common import load_config, read_jsonl  # noqa: E402
from detector import Classifier, Detector  # noqa: E402

cfg = load_config(ROOT / "config.toml")
# The tests check the detection LOGIC with the original (strict) numbers, so tuning
# config.toml for more clips doesn't break them.
cfg["detect"].update(percentile=97, multiplier=4.0, min_reactors=8, start_hot_bins=3,
                     start_window_bins=4, end_ratio=1.5, warmup_minutes=10)
cfg["limits"].update(cooldown_minutes=3, cooldown_override_ratio=1.5, max_clips_per_hour=4)
MIN = 60_000
T0 = 1_795_550_400_000


def run(msgs, **over):
    c = {k: dict(v) if isinstance(v, dict) else v for k, v in cfg.items()}
    for k, v in over.items():
        sec, key = k.split("__")
        c[sec][key] = v
    det = Detector(c)
    for m in sorted(msgs, key=lambda m: m["ts"]):
        det.close_until(m["ts"])
        det.add(m)
    det.flush()
    return det


def background(minutes, seed=1):
    r = random.Random(seed)
    out, t = [{"ts": T0, "type": "_connected", "user": "", "text": ""}], T0
    while t < T0 + minutes * MIN:
        t += r.expovariate(3 / 1000)
        out.append({"ts": int(t), "user": f"v{r.randrange(300)}", "type": "msg",
                    "text": r.choice(["lol", "nice", "where is he going", "W"]) if r.random() < .1
                    else r.choice(["what server", "who is that", "nice car", "go left"])})
    return out


def burst(at_ms, people, seed, text="KEKW", secs=20):
    r = random.Random(seed)
    return [{"ts": int(at_ms + r.uniform(0, secs * 1000)), "user": f"b{seed}_{i}", "type": "msg",
             "text": text} for i in range(people) for _ in range(2)]


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    if not cond:
        global failed
        failed = True


failed = False

# 1. classifier
c = Classifier(cfg)
for text, want in [("KEKW KEKW KEKW", "laugh"), ("LMAOOOO", "laugh"), ("💀💀", "laugh"),
                   ("WHAT", "wow"), ("NO WAY", "wow"), ("what server is this", None),
                   ("???", "agitated"), ("NOOOOOO", "agitated"), ("D:", "agitated"),
                   ("THIS IS INSANE", "agitated"), ("LETS GOOOO", "hype"), ("CLIP IT", "hype"),
                   ("W", "lw"), ("L", "lw"), ("Kappa Kappa Kappa", "emote"), ("🔥🔥🔥", "spicy"), ("🙏🙏🙏", "emote"), ("ayo 😳", "spicy"),
("lol i thought he was gonna crash the car into the whole wall", None)]:
    check(f"classify {text!r}", c.classify(text) == want, f"-> {c.classify(text)}")
for user, text in [("Nightbot", "follow!"), ("x", "!uptime"), ("x", "hi"), ("x", "o7"),
                   ("x", "hiii"), ("x", "gn chat"), ("x", "!join")]:
    check(f"noise {user}:{text!r}", c.is_noise(user, text))

# 2. the big fake log: only the two real bursts
log = ROOT / "tests" / "fake_chat.jsonl"
subprocess.run([sys.executable, str(ROOT / "tests" / "make_fake_chat.py"), str(log)], check=True,
               capture_output=True)
d = run(read_jsonl(log))
starts = [(m["start_ms"] - T0) / MIN for m in d.moments]
check("fake log -> exactly 2 moments", len(d.moments) == 2, f"starts at minutes {starts}")
check("moment 1 is the laugh at 18:00", d.moments and 17.9 <= starts[0] <= 18.2 and d.moments[0]["dominant"] == "laugh")
check("moment 2 is the shock at 40:00", len(starts) > 1 and 39.9 <= starts[1] <= 40.2)

# 3. two bursts 15 s apart merge into one moment
bg = background(25)
d = run(bg + burst(T0 + 15 * MIN, 30, 1, secs=15) + burst(T0 + 15 * MIN + 30_000, 30, 2, "WTF", 15))
check("bursts 15 s apart merge", len(d.moments) == 1,
      f"{len(d.moments)} moment(s), length {(d.moments[0]['end_ms']-d.moments[0]['start_ms'])/1000 if d.moments else 0:.0f}s")

# 4. cooldown: a similar burst 90 s after a clip is skipped...
d = run(background(25) + burst(T0 + 15 * MIN, 30, 3) + burst(T0 + 17 * MIN, 30, 4))
check("cooldown skips a similar burst", len(d.moments) == 1 and len(d.rejected) == 1
      and d.rejected[0]["rejected"] == "cooldown")
# ...unless it's 1.5x bigger
d = run(background(25) + burst(T0 + 15 * MIN, 20, 5) + burst(T0 + 17 * MIN, 80, 6))
check("cooldown overridden by a much bigger burst", len(d.moments) == 2)

# 5. hourly cap
bg = background(70)
bursts = sum((burst(T0 + (12 + 8 * k) * MIN, 30, 10 + k) for k in range(7)), [])
d = run(bg + bursts)
check("max 4 clips per hour", len(d.moments) == 4 and len(d.rejected) == 3,
      f"{len(d.moments)} clipped, {len(d.rejected)} skipped")

# 6. warm-up: a burst at minute 5 is ignored
d = run(background(15) + burst(T0 + 5 * MIN, 40, 20))
check("no detection during warm-up", len(d.moments) == 0)

sys.exit(1 if failed else 0)
