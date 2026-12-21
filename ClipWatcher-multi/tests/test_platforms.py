"""Offline tests for YouTube + Twitch-VOD support (no network: the web calls are faked).

    python tests\\test_platforms.py
"""
from __future__ import annotations

import json
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import common            # noqa: E402
import twitch_vod        # noqa: E402
import vod_clips         # noqa: E402
import youtube_chat as yt  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------- youtube ids ----
for s, want in [("dQw4w9WgXcQ", "dQw4w9WgXcQ"), ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5", "dQw4w9WgXcQ"),
                ("https://youtu.be/dQw4w9WgXcQ?si=x", "dQw4w9WgXcQ"), ("youtube.com/live/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
                ("https://www.youtube.com/@someone", None)]:
    check(f"video_id_from {s}", yt.video_id_from(s) == want, yt.video_id_from(s))
for s, want in [("2934045907", "2934045907"), ("https://www.twitch.tv/videos/2934045907?t=1h2m3s", "2934045907"),
                ("twitch.tv/lacy/v/123456", "123456"), ("https://twitch.tv/lacy", None)]:
    check(f"vod_id_from {s}", twitch_vod.vod_id_from(s) == want, twitch_vod.vod_id_from(s))
check("identify twitch", vod_clips.identify("https://www.twitch.tv/videos/2934045907") == ("twitch", "2934045907"))
check("identify youtube", vod_clips.identify("https://youtu.be/dQw4w9WgXcQ") == ("youtube", "dQw4w9WgXcQ"))

# ---------------------------------------------------------- youtube items ----
def text_item(user, runs, usec=1_700_000_000_000_000, mid="a", kind="liveChatTextMessageRenderer"):
    return {kind: {"id": mid, "timestampUsec": str(usec), "authorName": {"simpleText": "@" + user},
                   "message": {"runs": runs}}}


r = yt.parse_item(text_item("Bob", [{"text": "LMAO "}, {"emoji": {"emojiId": "😂", "shortcuts": [":joy:"]}}]))
check("yt text+emoji", r["text"] == "LMAO 😂" and r["user"] == "bob" and r["emotes"] == 1
      and not r.get("emote_only") and r["ts"] == 1_700_000_000_000, r)
r = yt.parse_item(text_item("Amy", [{"emoji": {"emojiId": "UCx/abc", "shortcuts": [":_lacyLUL:"], "isCustomEmoji": True}},
                                    {"text": " "},
                                    {"emoji": {"emojiId": "UCx/abc", "shortcuts": [":_lacyLUL:"], "isCustomEmoji": True}}]))
check("yt custom emote wall", r["text"] == "_lacyLUL _lacyLUL" and r["emote_only"] and r["emotes"] == 2, r)
r = yt.parse_item(text_item("Rich", [{"text": "W stream"}], kind="liveChatPaidMessageRenderer"))
check("yt super chat counts as a message", r["type"] == "msg" and r["text"] == "W stream", r)
gift = {"liveChatSponsorshipsGiftPurchaseAnnouncementRenderer": {
    "id": "g", "timestampUsec": "1700000000000000",
    "header": {"liveChatSponsorshipsHeaderRenderer": {"authorName": {"simpleText": "@Giver"}}}}}
check("yt gift memberships = gift bomb", yt.parse_item(gift)["type"] == "submysterygift")
check("yt unknown item ignored", yt.parse_item({"liveChatViewerEngagementMessageRenderer": {}}) is None)

# the classifier treats a YouTube emote wall / emoji line as an emote reaction
from detector import Classifier  # noqa: E402
cl = Classifier(common.load_config())
check("classifier: yt custom emote laugh", cl.classify("_lacyLUL _lacyLUL", 2, True) == "laugh")
check("classifier: emoji-only spam", cl.classify("😂😂😂", 3, True) == "laugh")

# ----------------------------------------------------- page / continuation ----
html = 'x var ytInitialData = {"a": {"b": [1, 2]}, "s": "};"};</script>'
check("page_json", yt.page_json(html, "ytInitialData") == {"a": {"b": [1, 2]}, "s": "};"})
renderer = {"header": {"liveChatHeaderRenderer": {"viewSelector": {"sortFilterSubMenuRenderer": {"subMenuItems": [
    {"title": "Top chat", "continuation": {"reloadContinuationData": {"continuation": "TOP"}}},
    {"title": "Live chat", "continuation": {"reloadContinuationData": {"continuation": "ALL"}}}]}}}},
    "continuations": [{"invalidationContinuationData": {"continuation": "DEFAULT"}}]}
check("picks full 'Live chat', not 'Top chat'", yt._all_chat_continuation(renderer) == "ALL")
check("falls back to default continuation", yt._all_chat_continuation({"continuations": renderer["continuations"]}) == "DEFAULT")

# ----------------------------------------------------- youtube replay (fake) --
WATCH = ('<script>ytcfg.set({"INNERTUBE_API_KEY":"KEY","INNERTUBE_CLIENT_VERSION":"2.2025"});'
         'var ytInitialData = ' + json.dumps({"contents": {"twoColumnWatchNextResults": {"conversationBar": {
             "liveChatRenderer": renderer}}}}) + ';</script>')
pages = []
for p in range(3):
    acts = [{"replayChatItemAction": {"videoOffsetTimeMsec": str(p * 10_000 + i * 1000),
                                      "actions": [{"addChatItemAction": {"item": text_item(
                                          f"u{i}", [{"text": f"msg {p}-{i}"}], mid=f"{p}-{i}")}}]}}
            for i in range(5)]
    cont = [{"liveChatReplayContinuationData": {"continuation": f"C{p + 1}"}}] if p < 2 else []
    pages.append({"continuationContents": {"liveChatContinuation": {"actions": acts, "continuations": cont}}})
REPLAY_PAGE = ('ytcfg.set({"INNERTUBE_API_KEY":"KEY","INNERTUBE_CLIENT_VERSION":"2.2025"});'
               'window["ytInitialData"] = ' + json.dumps({"continuationContents": {"liveChatContinuation": {
                   "header": renderer["header"]}}}) + ';')
calls = []
yt.get = lambda url, timeout=20: REPLAY_PAGE if "live_chat_replay" in url else WATCH


def fake_post(url, body, timeout=20):
    calls.append((url, body))
    return pages[len(calls) - 1]


yt.post_json = fake_post
got = list(yt.replay_messages("dQw4w9WgXcQ"))
check("yt replay: all pages read", len(got) == 15 and got[-1][0] == 24_000, len(got))
check("yt replay: starts from full chat + sends player offset",
      calls[0][1]["continuation"] == "ALL" and calls[1][1]["currentPlayerState"]["playerOffsetMs"] == "4000"
      and "key=KEY" in calls[0][0] and calls[0][1]["context"]["client"]["clientVersion"] == "2.2025")

# ------------------------------------------------------ youtube live (fake) ---
LIVE = 'var ytInitialData = ' + json.dumps({"contents": {"liveChatRenderer": renderer}}) + ';'
live_pages = [
    {"continuationContents": {"liveChatContinuation": {
        "actions": [{"addChatItemAction": {"item": text_item("a", [{"text": "hi"}], mid="1")}},
                    {"addChatItemAction": {"item": text_item("b", [{"text": "LOL"}], mid="2")}}],
        "continuations": [{"timedContinuationData": {"continuation": "N1", "timeoutMs": 10}}]}}},
    {"continuationContents": {"liveChatContinuation": {   # repeats id 2: must be dropped
        "actions": [{"addChatItemAction": {"item": text_item("b", [{"text": "LOL"}], mid="2")}},
                    {"addChatItemAction": {"item": text_item("c", [{"text": "W"}], mid="3")}}],
        "continuations": []}}},                            # chat closed
]
yt.get = lambda url, timeout=20: LIVE
calls.clear()
yt.post_json = lambda url, body, timeout=20: (calls.append(body), live_pages[len(calls) - 1])[1]
recs = list(yt.live_messages("dQw4w9WgXcQ"))
check("yt live: messages, no duplicates, ends when chat closes",
      [r["text"] for r in recs] == ["hi", "LOL", "W"], [r["text"] for r in recs])

# chat.py's YouTube reader: offline -> waits; live -> _connected line + messages
import chat  # noqa: E402

tmp = Path(tempfile.mkdtemp())
try:
    cfg = common.load_config(Path(__file__).resolve().parent.parent / "channels" / "_youtube_example" / "config.toml")
    cfg["paths"]["chat_log"] = tmp / "chat.jsonl"

    class Log:
        lines = []

        def info(self, *a):
            self.lines.append(a[0] % a[1:] if len(a) > 1 else a[0])

    state = {"n": 0}

    def fake_find(url):
        state["n"] += 1
        if state["n"] == 1:
            raise yt.NotLive("not live")
        return "dQw4w9WgXcQ"

    yt.find_live_video = fake_find
    yt.live_messages = lambda vid, stop: iter([{"ts": 1, "user": "a", "text": "KEKW", "type": "msg", "id": "1"}])
    chat.time.sleep = lambda s: None            # don't actually wait
    rd = chat.make_reader(cfg, Log())
    check("chat.make_reader picks YouTube", isinstance(rd, chat.YouTubeChatReader))
    deadline = time.time() + 0.3
    rd.run(stop_at=deadline)
    lines = common.read_jsonl(tmp / "chat.jsonl")
    check("yt reader: _connected then messages, no 'id' kept",
          lines and lines[0]["type"] == "_connected" and any(l.get("text") == "KEKW" and "id" not in l for l in lines),
          lines[:3])
    check("yt reader: logged the offline wait", any("offline" in l for l in Log.lines), Log.lines[:3])
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    chat.time.sleep = time.sleep

# ------------------------------------------------------ twitch vod (fake) -----
def node(i, off, text, emote=False):
    frags = [{"text": text, "emote": {"emoteID": "1"} if emote else None}]
    return {"cursor": f"c{i}", "node": {"id": f"n{i}", "contentOffsetSeconds": off,
                                        "commenter": {"login": f"User{i % 7}"}, "message": {"fragments": frags}}}


# a fake 1-hour VOD: 3 messages every second (one of them an emote), plus a 40-message
# burst inside second 1800 (bigger than a page). Like Twitch: a page for offset X holds
# 25 messages starting a little BEFORE X.
ALL = []
for s in range(3600):
    for k in range(40 if s == 1800 else 3):
        ALL.append(node(len(ALL), s, "LUL" if k == 0 else "ok", emote=(k == 0)))


def fake_page(vid, cursor, offset):
    i = next(j for j, e in enumerate(ALL) if e["node"]["contentOffsetSeconds"] >= max(0, offset - 2))
    page = ALL[i:i + 25]
    return page, i + 25 < len(ALL)


twitch_vod._page = fake_page
tw = list(twitch_vod.chat_messages("1", duration=3600))
from collections import Counter  # noqa: E402

per_sec = Counter(o // 1000 for o, _ in tw)
check("twitch vod chat: parallel slices get every message once, in order",
      all(per_sec[s] == 3 for s in range(3600) if s != 1800) and len(per_sec) == 3600
      and [o for o, _ in tw] == sorted(o for o, _ in tw), sorted(per_sec.items())[:3])
# Twitch can't page inside one second anonymously: a second busier than one page keeps
# about a page of messages (still a huge spike for the detector), and the download moves on
check("twitch vod chat: second busier than a page keeps a full page, no hang", per_sec[1800] >= 20, per_sec[1800])
check("twitch vod chat: emote-only flag + lowercase user", tw[0][1]["emote_only"] and tw[0][1]["user"] == "user0")

# --------------------------------------------- ended stream: chat -> moments --
cfg = common.load_config()
base = 1_765_000_000.0
rng = random.Random(1)
msgs = []
for s in range(0, 3600):                      # an hour of normal chat, ~2 msgs/s
    for k in range(2):
        msgs.append({"ts": int((base + s + rng.random()) * 1000), "user": f"v{rng.randint(0, 400)}",
                     "text": rng.choice(["what game is this", "he is so good at this", "nice car",
                                         "where is he going", "chat is slow today"]), "type": "msg"})
for s in range(2000, 2020):                   # a real moment at 33:20: 40 people laughing
    for k in range(12):
        msgs.append({"ts": int((base + s + rng.random()) * 1000), "user": f"r{rng.randint(0, 40)}",
                     "text": rng.choice(["KEKW", "LMAO", "💀💀💀", "im dead"]), "type": "msg"})
moms = vod_clips.chat_moments(cfg, msgs)
check("ended stream: the burst is found", any(1990 <= m["peak_ms"] / 1000 - base <= 2025 for m in moms),
      [(m["peak_ms"] / 1000 - base, m["final_score"]) for m in moms])
best = max(moms, key=lambda m: m["final_score"])
import cutter  # noqa: E402

(a, b), = cutter.plan_ranges(cfg, best)[:1]
check("ended stream: clip window lands on the moment (video time)",
      1985 - cfg["stream"]["stream_delay"] - 25 <= a - base <= 2005 and b - base <= 2060, (a - base, b - base))

info = {"start": base, "duration": 3600, "heatmap": [
    {"start_time": i * 36, "end_time": (i + 1) * 36, "value": v}
    for i, v in enumerate([1.0, .2, .3, .9, .3, .2] + [.1] * 50 + [.4, .7, .4] + [.1] * 41)]}
hm = vod_clips.heatmap_moments(cfg, info)
check("heatmap: peaks found, 0:00 intro skipped, strongest first",
      [round(m["peak_ms"] / 1000 - base - cfg["stream"]["stream_delay"]) for m in hm] == [126, 2070], hm)
check("heat_at", vod_clips.heat_at(info, 130) == 0.9 and vod_clips.heat_at(info, 5000) == 0.0)

# ------------------------------------------------------------ viewer clips ----
def fake_post_clips(body, retries=5):
    q = body["query"]
    period = q.split("period:")[1].split(",")[0]
    nodes = {"LAST_DAY": [("1", "777", 100, 30, 500), ("2", "999", 50, 30, 9)],   # 2 = other VOD
             "LAST_WEEK": [("1", "777", 100, 30, 500), ("3", "777", 110, 30, 300),  # 1 again: dedupe
                           ("4", "777", 900, 30, 4000), ("5", "777", None, 30, 1),   # 5: no offset
                           ("6", "777", 2500, 30, 100)]}                             # 6: weak lone clip
    edges = [{"node": {"id": i, "title": f"clip{i}", "viewCount": v, "durationSeconds": d,
                       "videoOffsetSeconds": o, "video": {"id": vid}}}
             for i, vid, o, d, v in nodes.get(period, [])]
    return {"data": {"user": {"clips": {"edges": edges}}}}


real_post = twitch_vod._post
twitch_vod._post = fake_post_clips
vc = twitch_vod.viewer_clips("777", "lacy")
twitch_vod._post = real_post
check("viewer clips: only this VOD, deduped, need an offset",
      [c["offset"] for c in vc] == [100, 110, 900, 2500], vc)
grp = twitch_vod.group_clips(vc)
check("viewer clips: overlapping clips grouped as one moment",
      len(grp) == 3 and grp[0]["count"] == 2 and grp[0]["views"] == 800 and grp[0]["end"] == 140
      and grp[0]["title"] == "clip1", grp)


class Q:
    def info(self, *a):
        pass


cfg = common.load_config()
d = cfg["stream"]["stream_delay"]
info = {"start": base, "duration": 3600}
# chat moments: one whose window (128-158 s) overlaps the viewers' 100-140 s clips but
# whose peak (150 s) is outside them; two that viewers didn't clip
chat = [{"start_ms": int((base + a + d) * 1000), "end_ms": int((base + b + d) * 1000),
         "peak_ms": int((base + p + d) * 1000), "final_score": s}
        for a, b, p, s in ((128, 158, 150, 100.0), (1990, 2010, 2000, 80.0), (2990, 3010, 3000, 50.0))]
out = vod_clips.apply_viewer_clips(cfg, [dict(m) for m in chat], grp, info, Q())
boosted = [m for m in out if m.get("viewer_clips") and "source" not in m]
# strength = 1 extra clip + 3 x 800/4000 views = 1.6 -> x(1.25 + 0.8)
check("viewer clips: overlapping chat moment counts as the same moment and ranks higher",
      len(boosted) == 1 and boosted[0]["final_score"] == 205.0 and boosted[0]["viewer_clips"] == 2, boosted)
new = [m for m in out if m.get("source") == "viewer_clips"]
check("viewer clips: strong moment chat missed is added (= 3rd-best chat moment); weak lone clip skipped",
      len(new) == 1 and new[0]["final_score"] == 50.0 and new[0]["viewer_clip_views"] == 4000, new)
two = [{"start_ms": int((base + a + d) * 1000), "end_ms": int((base + b + d) * 1000),
         "peak_ms": int((base + p + d) * 1000), "final_score": 10.0}
        for a, b, p in ((60, 125, 70), (110, 170, 125))]     # both overlap the 100-140 s clips
out2 = vod_clips.apply_viewer_clips(cfg, two, grp[:1], info, Q())
check("viewer clips: a group of clips boosts only the nearest moment, not both",
      [bool(m.get("viewer_clips")) for m in out2[:2]] == [False, True], out2[:2])
weak_chat = [{"start_ms": int((base + 890 + d) * 1000), "end_ms": int((base + 935 + d) * 1000),
              "peak_ms": int((base + 920 + d) * 1000), "final_score": 1.0}] + [dict(m) for m in chat]
out3 = vod_clips.apply_viewer_clips(cfg, weak_chat, grp, info, Q())
check("viewer clips: barely-noticed-by-chat moment scores at least what the clips alone earn",
      out3[0]["final_score"] == 50.0, out3[0])
(a, b), = cutter.plan_ranges(cfg, new[0])[:1]
check("viewer clips: added clip covers the viewers' clip window",
      a - base <= 900 and b - base >= 925 and b - a <= 60, (a - base, b - base))

print()
print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
