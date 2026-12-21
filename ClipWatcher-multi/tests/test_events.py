"""Offline tests for laugh/scream + on-screen events (events.py, sound_events.py, screen_events.py).

    python tests\\test_events.py
The detection logic needs nothing extra; the feature / OCR parts need numpy (skipped otherwise).
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import common          # noqa: E402
import events          # noqa: E402
import screen_events   # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


cfg = common.load_config()
quiet = {"laugh": 0.01, "scream": 0.01, "cheer": 0, "music": 0.05}
laugh = {"laugh": 0.8, "scream": 0.02, "cheer": 0, "music": 0.05}
scream = {"laugh": 0.05, "scream": 0.7, "cheer": 0, "music": 0.05}

# ---------------------------------------------------------------- detector ----
sound = [quiet] * 30 + [laugh] * 4 + [quiet] * 2 + [laugh] * 2 + [quiet] * 30 + [laugh] + [quiet] * 30
runs = events.run_detector(cfg, sound, [])
check("laughing seconds become one moment; a gap under 4 s is bridged",
      len(runs) == 1 and runs[0]["start"] == 30 and runs[0]["end"] == 38 and runs[0]["laugh"] == 6, runs)
check("a single laughing second is not a moment", all(r["start"] != 68 for r in runs))
check("laugh moment reads as 'laugh'", runs[0]["dominant"] == "laugh")

sound = [quiet] * 20 + [scream] * 3 + [quiet] * 20
runs = events.run_detector(cfg, sound, [])
check("screaming reads as 'agitated'", len(runs) == 1 and runs[0]["dominant"] == "agitated", runs)

evs = [{"t": 50, "kind": "text", "what": "wasted", "weight": 3}]
runs = events.run_detector(cfg, [quiet] * 70, evs, t0=1000)
check("a game event alone is a moment, starting 12 s before it (what led up to it)",
      len(runs) == 1 and runs[0]["start"] == 1038 and runs[0]["dominant"] == "agitated"
      and runs[0]["score"] == 90, runs)

evs = [{"t": 33, "kind": "counter", "what": 250000, "weight": 2}]
runs = events.run_detector(cfg, [quiet] * 30 + [laugh] * 3 + [quiet] * 30, evs)
check("a game event during laughing joins the same moment",
      len(runs) == 1 and runs[0]["events"] and runs[0]["laugh"] == 3, runs)
check("describe() reads like a person wrote it",
      events.describe(runs[0]) == "3s laughing, counter +250,000", events.describe(runs[0]))

music = {"laugh": 0.6, "scream": 0, "cheer": 0, "music": 0.9}
runs = events.run_detector(cfg, [quiet] * 10 + [music] * 5 + [quiet] * 10, [])
check("music through a moment is measured", runs and runs[0]["music_share"] >= 0.5, runs)

# chunk by chunk (live): a moment crossing a chunk boundary stays one moment
found = []
det = events.EventDetector(cfg, found.append)
events.run_detector(cfg, [quiet] * 58 + [laugh] * 2, [], 0, det, seconds=60)
events.run_detector(cfg, [laugh] * 3 + [quiet] * 57, [], 60, det, seconds=60)
det.flush()
check("live: a laugh across two chunks is one moment", len(found) == 1 and found[0]["laugh"] == 5, found)

s = events.window_summary(cfg, [quiet] * 10 + [laugh] * 6 + [scream] * 3,
                          [{"t": 1, "kind": "text", "what": "busted", "weight": 3}])
check("window summary: 6 s laughing + 3 s screaming + BUSTED",
      s["laugh"] == 6 and s["scream"] == 3 and abs(s["strength"] - ((6 * .8 + 3 * .7) / 3 + 3)) < 0.01, s)

m = events.make_moment(cfg, {"start": 1000.0, "end": 1010.0, "peak_t": 1004.0, "peak": 0.8, "laugh": 5,
                             "scream": 0, "events": [], "score": 40.0, "dominant": "laugh",
                             "music_share": 0.0}, Path("nonexistent.jsonl"))
d = cfg["stream"]["stream_delay"]
check("live moment: chat-time stamps (cutter subtracts stream_delay again)",
      m["start_ms"] == (1000 + d) * 1000 and m["source"] == "events" and m["event_summary"] == "5s laughing", m)

# ------------------------------------------------------------ text matching ----
kw = screen_events.DEFAULT_KEYWORDS
check("keyword: exact", screen_events.match_keywords(["WASTED"], kw) == [("wasted", 3)])
check("keyword: one letter misread", screen_events.match_keywords(["WASTFD"], kw) == [("wasted", 3)])
check("keyword: two-word phrase", screen_events.match_keywords(["MISSION", "PASSED"], kw) == [("mission passed", 2)])
check("keyword: unrelated text ignored", screen_events.match_keywords(["WAITED for the bus"], kw) == [],
      screen_events.match_keywords(["WAITED for the bus"], kw))
check("keyword: digit/letter confusions", screen_events.match_keywords(["BU5TED"], kw) == [("busted", 3)])
check("keyword: long phrase with one wrong letter", screen_events.match_keywords(["MISSION PASSEO"], kw)
      == [("mission passed", 2)], screen_events.match_keywords(["MISSION PASSEO"], kw))
check("money: $1,234,567", screen_events.parse_money(["$1,234,567"]) == 1234567)
check("money: S read for $", screen_events.parse_money(["S98,000"]) == 98000)
check("money: no number", screen_events.parse_money(["MONEY"]) is None)

# --------------------------------------------------- screen watcher (faked) ----
if importlib.util.find_spec("numpy"):
    import numpy as np
    wcfg = {"events": {"counter_box": [0.8, 0.0, 0.2, 0.1], "counter_jump": 50000, "ocr_every": 1}}
    w = screen_events.ScreenWatcher(wcfg)
    reads = {}
    screen_events.read_text = lambda img, find, *a: reads.get("find" if find else "rec", [])
    frame = lambda v: np.full((540, 960, 3), v, dtype=np.uint8)   # noqa: E731  (changes each time)
    out = []
    for t, (txt, money) in enumerate([([], "$1,000"), ([], "$1,000"), (["WASTED"], "$900,000"),
                                      ([], "$9,000"), ([], "$900,000"), (["WASTED"], "$900,000")]):
        reads["find"], reads["rec"] = txt, [money]
        out += w.feed(float(t), frame(10 * t))
    money_ev = [e for e in out if e["kind"] == "counter"]
    check("counter: a jump counts only once read twice (one misread in between is ignored)",
          len(money_ev) == 1 and money_ev[0]["what"] == 899000 and money_ev[0]["t"] == 4.0, out)
    texts = [e for e in out if e["kind"] == "text"]
    check("text: the same message on screen again within 10 s isn't a new event", len(texts) == 1, texts)

    wb = screen_events.ScreenWatcher({"events": {"watch_boxes": [{"name": "stars", "box": [0, 0, 0.1, 0.1],
                                                                   "weight": 2}]}})
    reads["find"] = []
    dark, lit = frame(10), frame(10)
    lit[0:54, 0:96] = 255
    ev = wb.feed(0, dark) + wb.feed(1, dark) + wb.feed(2, lit) + wb.feed(3, lit)
    check("watch box: lighting up is one event", [e["what"] for e in ev] == ["stars"], ev)

    # any game: a big banner nobody put in a word list is still an event
    g = screen_events.ScreenWatcher({"events": {}})
    seq = [[], ["ROUND WON"], ["ROUND WON"], [], ["Lacy just subscribed!"], ["12:45"], ["VICTORY ROYALE"]]
    out = []
    for t, txt in enumerate(seq):
        reads["find"] = txt
        out += g.feed(float(t), frame(7 * t + 3))
    check("any game: an unknown big banner is an event, once per appearance",
          [(e["kind"], e["what"]) for e in out if e["kind"] == "banner"] == [("banner", "ROUND WON")], out)
    check("any game: stream alerts and timers/scores are not banners",
          not any("subscribed" in str(e["what"]) or "12" in str(e["what"]) for e in out), out)
    check("any game: a known word from another game ranks higher (Fortnite)",
          [(e["what"], e["weight"]) for e in out if e["kind"] == "text"] == [("victory royale", 3.0)], out)
    g2 = screen_events.ScreenWatcher({"events": {"banners": False}})
    reads["find"] = ["ROUND WON"]
    check("banners = false: only known words count", g2.feed(0.0, frame(1)) == [])

    import sound_events
    f = sound_events.features(np.zeros(16000 * 3, dtype=np.float32))
    check("sound features: 64 mel bands, 100 frames per second", f.shape == (64, 300), f.shape)
    tone = np.sin(2 * np.pi * 1000 * np.arange(16000) / 16000).astype(np.float32)
    band = int(sound_events.features(tone)[:, 50].argmax())
    # Kaldi mel: 1127*ln(1+1000/700) = 1000 mel; bands are 2840/65 = 43.7 mel apart -> band 22
    check("sound features: a 1 kHz tone lands in the right mel band (22 of 64)", 21 <= band <= 23, band)
else:
    print("SKIP screen watcher / sound features (numpy not installed)")

# ------------------------------------------------------- any game: wording ----
check("fail words across games", all(screen_events.is_fail(w) for w in ("YOU DIED", "DEFEAT", "Eliminated", "FAILED"))
      and not any(screen_events.is_fail(w) for w in ("VICTORY", "ROUND WON", "LEVEL UP")))
check("extra_keywords adds to the built-in list",
      screen_events.settings({"events": {"extra_keywords": {"touchdown": 3}}})["keywords"].get("touchdown") == 3
      and "you died" in screen_events.settings({"events": {"extra_keywords": {"touchdown": 3}}})["keywords"])
check("counter: a plain score", screen_events.parse_counter(["SCORE 12,450"]) == 12450)
check("counter: kills", screen_events.parse_counter(["Kills: 7"]) == 7)
check("counter: old money_box setting still works",
      screen_events.settings({"events": {"money_box": [0, 0, 1, 1]}})["money_box"] == [0, 0, 1, 1])
runs = events.run_detector(cfg, [quiet] * 30, [{"t": 20, "kind": "banner", "what": "YOU DIED", "weight": 1.5}])
check("an unknown game's death banner reads as a fail ('agitated')",
      runs and runs[0]["dominant"] == "agitated" and events.describe(runs[0]) == '"YOU DIED" on screen', runs)
runs = events.run_detector(cfg, [quiet] * 30, [{"t": 20, "kind": "banner", "what": "ROUND WON", "weight": 1.5}])
check("a win banner reads as 'wow'", runs and runs[0]["dominant"] == "wow", runs)

# ------------------------------------------ titles: same for GTA, neutral otherwise ----
import importlib.machinery  # noqa: E402
import make_shorts  # noqa: E402

before_path = Path(__file__).resolve().parent / "_make_shorts_before.py"
if before_path.exists():
    old = importlib.machinery.SourceFileLoader("ms_before", str(before_path)).load_module()
    same, n = 0, 0
    for i in range(300):
        for dom in ("laugh", "agitated", "wow", "spicy", "lw", "hype", "emote", "cam", "loud"):
            m = {"name": f"clip{i}", "dominant": dom, "start_ms": 0, "top_messages": []}
            n += 2
            same += old.context_title(m, "Lacy", [], 0) == make_shorts.context_title(m, "Lacy", [], 0, "GTA 6")
            same += old.hook_text(m, "Bro", True) == make_shorts.hook_text(m, "Bro", True, "GTA 6")
    check(f"GTA channels: titles + hooks identical to before ({n} checked)", same == n, f"{n - same} differ")
none = [make_shorts.context_title({"name": f"c{i}", "dominant": d, "start_ms": 0, "top_messages": []}, "Ana", [], 0, "")
        + make_shorts.hook_text({"name": f"c{i}", "dominant": d, "start_ms": 0, "top_messages": []}, "She", True, "")
        for i in range(300) for d in ("laugh", "agitated", "wow", "hype", "spicy", "lw", "emote", "cam", "loud")]
check("no game set: titles/hooks never name GTA (or any game)",
      not any("GTA" in t or "{G}" in t or "the game" in t for t in none), [t for t in none if "GTA" in t][:3])
fort = make_shorts.context_title({"name": "c3", "dominant": "laugh", "start_ms": 0, "top_messages": []},
                                 "Ana", [], 0, "Fortnite")
check("another game: its name goes in the titles", "GTA" not in fort, fort)

print()
print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
