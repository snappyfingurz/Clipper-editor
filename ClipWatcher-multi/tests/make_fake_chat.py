#!/usr/bin/env python3
"""Build a 50-minute fake chat log for testing the detector.

Contains: normal background chat (with the odd small "lol"), a sub train,
a gift bomb, a raid flood, one spammer, and exactly TWO real reaction bursts
(a laugh at 18:00 and a shocked/agitated one at 40:00).

    python tests/make_fake_chat.py tests/fake_chat.jsonl
"""
import json
import random
import sys

random.seed(7)
T0 = 1_795_550_400_000          # 2026-11-18 20:00:00 UTC in ms
MIN = 60_000
out = []


def msg(t, user, text, typ="msg"):
    out.append({"ts": int(t), "user": user, "text": text, "type": typ})


regulars = [f"viewer{i}" for i in range(300)]
ordinary = ["what server is this", "is he going to the bank", "who is that guy",
            "this car is fast", "how long has he been live", "the cops are coming",
            "nice drive", "he should go left", "what time is it there", "first time here",
            "that outfit is clean", "chat is he wanted", "did he get the money",
            "lacy what's your sens", "the map is huge", "is this nopixel"]
small_react = ["lol", "KEKW", "LUL", "W", "Pog", "lmao", "bruh"]

msg(T0, "", "", "_connected")

# --- 50 minutes of background chat: ~3 msgs/s, a little natural reacting ----
t = T0
while t < T0 + 50 * MIN:
    t += random.expovariate(3 / 1000)
    u = random.choice(regulars)
    if random.random() < 0.10:
        msg(t, u, random.choice(small_react))
    else:
        msg(t, u, random.choice(ordinary))
    if random.random() < 0.01:
        msg(t + 50, "Nightbot", "Follow on twitter! twitter.com/lacy")
    if random.random() < 0.01:
        msg(t + 80, u, random.choice(["!discord", "!uptime", "hi", "gn chat", "o7"]))

# little natural mini-bursts (4-5 people laughing) every few minutes: NOT clips
for minute in (12, 15, 23, 29, 36, 44, 47):
    for _ in range(5):
        msg(T0 + minute * MIN + random.uniform(0, 8000), random.choice(regulars), "KEKW")

# --- sub train at 14:00: 40 subs over 60 s, a few people say PogU ----------
for i in range(40):
    msg(T0 + 14 * MIN + i * 1500, f"subber{i}", f"subscribed for {i+1} months!", "resub")
for i in range(6):
    msg(T0 + 14 * MIN + random.uniform(0, 60000), random.choice(regulars), "PogU")

# --- REAL BURST 1 at 18:00: 40 people laughing over ~25 s -------------------
laughers = random.sample(regulars, 40)
for u in laughers:
    for _ in range(random.randint(1, 3)):
        msg(T0 + 18 * MIN + random.uniform(0, 25000), u,
            random.choice(["KEKW", "KEKW KEKW KEKW", "LMAOOO", "ICANT", "OMEGALUL", "💀💀💀"]))

# --- gift bomb at 21:00: 50 gifted subs, 25 people say W / LETS GO ----------
msg(T0 + 21 * MIN, "bigdonor", "", "submysterygift")
for i in range(50):
    msg(T0 + 21 * MIN + 200 + i * 100, "bigdonor", "", "subgift")
for u in random.sample(regulars, 25):
    msg(T0 + 21 * MIN + random.uniform(500, 15000), u, random.choice(["W", "W DONO", "LETS GOOO"]))

# --- raid at 26:00: 120 raiders flood with hellos and hype ------------------
msg(T0 + 26 * MIN, "otherstreamer", "", "raid")
for i in range(120):
    msg(T0 + 26 * MIN + random.uniform(1000, 45000), f"raider{i}",
        random.choice(["RAID HYPE", "hi", "hello lacy", "LETS GOOO", "Pog raid", "W RAID"]))

# --- spammer at 32:00: one user spams KEKW twice a second for a minute ------
for i in range(120):
    msg(T0 + 32 * MIN + i * 500, "spammer99", "KEKW KEKW KEKW")

# --- REAL BURST 2 at 40:00: 45 people shocked / agitated over ~20 s ---------
shocked = random.sample(regulars, 45)
for u in shocked:
    for _ in range(random.randint(1, 3)):
        msg(T0 + 40 * MIN + random.uniform(0, 20000), u,
            random.choice(["WHAT", "NO WAY", "???", "WTF", "NOOOOO", "WHAT ?!"]))

out.sort(key=lambda m: m["ts"])
with open(sys.argv[1] if len(sys.argv) > 1 else "fake_chat.jsonl", "w", encoding="utf-8") as f:
    for m in out:
        f.write(json.dumps(m, ensure_ascii=False) + "\n")
print(f"wrote {len(out)} lines")
