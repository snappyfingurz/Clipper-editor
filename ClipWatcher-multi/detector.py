#!/usr/bin/env python3
"""detector.py — turn chat.jsonl into a queue of "moments" worth clipping.

Pipeline for every chat message:
  1. filter noise (bots, !commands, greetings, giveaway entries, raid/gift floods)
  2. classify it: laugh / wow / agitated / hype / ordinary
  3. add it to its 5-second bin

When a bin closes it gets a score, which is compared with this channel's own
rolling 30-minute baseline. Clusters of "hot" bins become spikes; nearby spikes
are merged into one moment; rate limits decide whether the moment is clipped.

Accepted moments are written to queue/<id>.json for cutter.py.
The Detector class is pure logic (no files, no clock) so replay.py reuses it.
"""
from __future__ import annotations

import bisect
import re
import statistics
import time
from collections import Counter, deque
from dataclasses import dataclass, field

BUILTIN_BOTS = {"nightbot", "streamelements", "moobot", "fossabot", "streamlabs"}
GROUPS = ("laugh", "wow", "agitated", "hype", "spicy", "lw", "emote")
# "emote": emote-only / sticker / emoji spam. Not a word list: decided in classify().
WORD_GROUPS = GROUPS[:-1]


# ============================================================ classifier ====
class Classifier:
    """Decides whether a chat message is noise, a reaction (and which), or ordinary."""

    def __init__(self, cfg: dict):
        f = cfg["filter"]
        self.ignore = BUILTIN_BOTS | {u.lower() for u in f.get("ignore_users", [])}
        self.greetings = {g.lower() for g in f.get("greetings", [])}
        self.giveaway = {g.lower() for g in f.get("giveaway_keywords", [])}
        self.max_words = f.get("max_reaction_words", 8)
        # words that can sit next to a greeting without making it a real message
        from common import channel_name
        self.fillers = {"chat", "everyone", "all", "guys", "yall", "y'all", "lacy", channel_name(cfg)}
        self.caps = cfg["reactions"].get("caps_is_agitated", True)
        self.patterns = {}
        self.emote_spam = cfg["reactions"].get("emote_spam", True)
        for g in WORD_GROUPS:
            alts = "|".join(f"(?:{p})" for p in cfg["reactions"].get(g, []))
            # whole-word match; \w boundaries also work around emoji and punctuation
            self.patterns[g] = re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.I) if alts else None

    def is_noise(self, user: str, text: str) -> bool:
        t = text.strip().lower()
        if user.lower() in self.ignore:
            return True
        if t.startswith("!") and t not in self.giveaway:
            return True  # bot command
        if t in self.giveaway:
            return True
        # bare greeting, also with an @mention or a repeated letter ("hiii", "o7 o7")
        words = [w for w in re.split(r"\s+", t)
                 if w and not w.startswith("@") and w.rstrip("!.") not in self.fillers]
        if words and all(re.sub(r"(.)\1+$", r"\1", w).rstrip("!.") in self.greetings
                         or w.rstrip("!.") in self.greetings for w in words):
            return True
        return False

    def classify(self, text: str, emotes: int = 0, emote_only: bool = False) -> str | None:
        """Return a reaction group name, or None for ordinary chat.
        emotes / emote_only come from Twitch's IRC tags (see chat.py)."""
        words = text.split()
        if not words:
            return None
        if self.emote_spam and (emote_only or self.is_emote_spam(words, emotes)):
            # an emote that is also a reaction word (KEKW, LUL, PogChamp) keeps its meaning
            for g in WORD_GROUPS:
                pat = self.patterns.get(g)
                if pat and pat.search(text):
                    return g
            return "emote"
        if len(words) > self.max_words:
            return None
        counts = {}
        for g, pat in self.patterns.items():
            if pat:
                n = len(pat.findall(text))
                if n:
                    counts[g] = n
        if counts:
            return max(WORD_GROUPS, key=lambda g: counts.get(g, 0))
        if self.caps:
            letters = [c for c in text if c.isalpha()]
            if len(letters) >= 4 and all(c.isupper() for c in letters):
                return "agitated"
        return None

    @staticmethod
    def is_emote_spam(words: list[str], emotes: int) -> bool:
        """Sticker/emote spam: mostly Twitch emotes, only emoji, or one word
        repeated 3+ times (how 7TV/BTTV emotes look, since IRC doesn't tag those)."""
        if emotes >= 2 and emotes * 2 >= len(words):
            return True
        if emotes and len(words) == 1:
            return True
        joined = "".join(words)
        if not any(c.isalnum() for c in joined) and any(ord(c) > 0x2000 for c in joined):
            return True               # emoji only
        return len(words) >= 3 and len({w.lower() for w in words}) == 1


def norm_text(text: str) -> str:
    """Key for 'most common messages': lowercase, single spaces, repeats collapsed."""
    t = " ".join(text.lower().split())
    words = t.split(" ")
    if len(set(words)) == 1 and len(words) > 1:  # "kekw kekw kekw" -> "kekw"
        t = words[0]
    return t[:80]


# ================================================================ bins ======
@dataclass
class Bin:
    idx: int
    reactors: set = field(default_factory=set)
    chatters: set = field(default_factory=set)
    react_msgs: int = 0
    ordinary: int = 0
    groups: Counter = field(default_factory=Counter)
    per_user: Counter = field(default_factory=Counter)
    texts: Counter = field(default_factory=Counter)
    display: dict = field(default_factory=dict)


@dataclass
class Spike:
    start_bin: int
    end_bin: int = 0              # exclusive
    peak: float = 0.0
    peak_bin: int = 0
    hot_bins: int = 0
    reactors: set = field(default_factory=set)
    groups: Counter = field(default_factory=Counter)
    texts: Counter = field(default_factory=Counter)
    display: dict = field(default_factory=dict)
    low_streak: int = 0
    hold_id: str = ""
    median: float = 0.0           # baseline median when the spike started

    def absorb(self, b: Bin, score: float, hot: bool):
        if score > self.peak:
            self.peak, self.peak_bin = score, b.idx
        self.hot_bins += hot
        self.reactors |= b.reactors
        self.groups.update(b.groups)
        self.texts.update(b.texts)
        for k, v in b.display.items():
            self.display.setdefault(k, v)


# ============================================================= detector =====
class Detector:
    """Pure detection logic. Feed messages in time order, call close_until()."""

    def __init__(self, cfg: dict, on_event=None, record_timeline=False):
        d = cfg["detect"]
        self.cfg = cfg
        self.c = Classifier(cfg)
        self.bin_ms = int(d["bin_seconds"] * 1000)
        self.hist_len = int(d["history_minutes"] * 60_000 / self.bin_ms)
        self.pct = d["percentile"]
        self.mult = d["multiplier"]
        self.min_reactors = d["min_reactors"]
        self.start_hot, self.start_win = d["start_hot_bins"], d["start_window_bins"]
        self.end_ratio = d["end_ratio"]
        self.end_bins = max(1, round(d["end_quiet_seconds"] * 1000 / self.bin_ms))
        self.merge_bins = round(d["merge_gap_seconds"] * 1000 / self.bin_ms)
        self.warmup_ms = int(d["warmup_minutes"] * 60_000)
        self.w = (d["weight_reactors"], d["weight_reaction_msgs"], d["weight_ordinary_msgs"])
        self.dom_share, self.dom_bonus = d["dominance_share"], d["dominance_bonus"]
        lim = cfg["limits"]
        self.cooldown_ms = int(lim["cooldown_minutes"] * 60_000)
        self.override = lim["cooldown_override_ratio"]
        self.max_per_hour = lim["max_clips_per_hour"]
        f = cfg["filter"]
        self.raid_pause = int(f["pause_after_raid"] * 1000)
        self.gift_pause = int(f["pause_after_gift_bomb"] * 1000)
        self.user_cap = f["max_msgs_per_user_per_bin"]

        self.on_event = on_event or (lambda kind, data: None)
        self.timeline = [] if record_timeline else None
        self.reset_baseline(None)
        self.last_clip = None           # {"end_ms", "peak"}
        self.clip_starts = deque()      # start_ms of accepted clips (hourly cap)
        self.moments = []               # accepted moments (for replay stats)
        self.rejected = []

    # ---- state -----------------------------------------------------------
    def reset_baseline(self, now_ms):
        """Start (or restart) after a stream start / chat reconnect."""
        self.bins: dict[int, Bin] = {}
        self.next_bin = None            # next bin index to close
        self.history = deque()          # (bin_idx, score) — excludes spike bins
        self.sorted_hist = []           # same scores, kept sorted
        self.recent = deque(maxlen=self.start_win)  # (bin_idx, hot)
        self.spike: Spike | None = None
        self.pending: Spike | None = None   # ended spike waiting for the merge gap
        self.pauses = []                # (from_ms, to_ms)
        self.chatter_bins = deque()     # (bin_idx, set of chatters) for last 10 min
        self.warm_until = (now_ms + self.warmup_ms) if now_ms is not None else None

    def _hist_add(self, idx, score):
        self.history.append((idx, score))
        bisect.insort(self.sorted_hist, score)
        while len(self.history) > self.hist_len:
            _, old = self.history.popleft()
            del self.sorted_hist[bisect.bisect_left(self.sorted_hist, old)]

    def _hist_drop_from(self, idx):
        """Remove bins >= idx from the baseline (they turned out to be a spike)."""
        while self.history and self.history[-1][0] >= idx:
            _, s = self.history.pop()
            del self.sorted_hist[bisect.bisect_left(self.sorted_hist, s)]

    def median(self):
        return statistics.median(self.sorted_hist) if self.sorted_hist else 0.0

    def percentile(self):
        h = self.sorted_hist
        if not h:
            return 0.0
        k = min(len(h) - 1, max(0, int(round(self.pct / 100 * len(h) + 0.5)) - 1))
        return h[k]

    # ---- input -----------------------------------------------------------
    def add(self, m: dict):
        """Feed one chat.jsonl record (in roughly increasing ts order)."""
        ts, typ = m["ts"], m.get("type", "msg")
        if typ == "_connected":
            gap = m.get("gap_ms")
            if gap is not None and gap <= 60_000 and self.next_bin is not None:
                # a quick reconnect: the baseline is still valid, just carry on
                self.on_event("reconnect", {"ts": ts, "gap_ms": gap})
                return
            self.flush()
            self.reset_baseline(ts)
            self.on_event("warmup", {"ts": ts, "reason": "chat connected"})
            return
        if self.warm_until is None:
            self.warm_until = ts + self.warmup_ms
        if typ == "raid":
            self.pauses.append((ts, ts + self.raid_pause))
            self.on_event("pause", {"ts": ts, "reason": "raid", "seconds": self.raid_pause / 1000})
            return
        if typ == "submysterygift":
            self.pauses.append((ts, ts + self.gift_pause))
            self.on_event("pause", {"ts": ts, "reason": "gift bomb", "seconds": self.gift_pause / 1000})
            return
        if typ != "msg":
            return                      # subs, resubs, announcements...
        idx = ts // self.bin_ms
        if self.next_bin is None:
            self.next_bin = idx
        if idx < self.next_bin:
            idx = self.next_bin         # late message: count it in the open bin
        user, text = m.get("user", ""), m.get("text", "")
        if self.c.is_noise(user, text):
            return
        b = self.bins.get(idx) or self.bins.setdefault(idx, Bin(idx))
        b.chatters.add(user)
        b.per_user[user] += 1
        if b.per_user[user] > self.user_cap:
            return                      # spammer: ignore the excess
        key = norm_text(text)
        b.texts[key] += 1
        b.display.setdefault(key, text.strip()[:80])
        g = self.c.classify(text, m.get("emotes", 0), m.get("emote_only", False))
        if g:
            b.reactors.add(user)
            b.react_msgs += 1
            b.groups[g] += 1
        else:
            b.ordinary += 1

    def close_until(self, ts_ms):
        """Close every bin that ends at or before ts_ms."""
        if self.next_bin is None:
            return
        while (self.next_bin + 1) * self.bin_ms <= ts_ms:
            self._close(self.next_bin)
            self.next_bin += 1

    def flush(self):
        """End of input: close the open bin and finish any spike."""
        if self.next_bin is not None:
            last = max(self.bins) if self.bins else self.next_bin
            self.close_until((last + 1) * self.bin_ms)
        if self.spike:
            self.spike.end_bin = self.next_bin or self.spike.start_bin + 1
            self.pending, self.spike = self.spike, None
        if self.pending:
            self._finalize(self.pending)
            self.pending = None

    # ---- scoring ---------------------------------------------------------
    def score(self, b: Bin) -> float:
        wr, wm, wo = self.w
        s = len(b.reactors) * wr + b.react_msgs * wm + b.ordinary * wo
        if b.react_msgs and max(b.groups.values()) / b.react_msgs >= self.dom_share:
            s *= self.dom_bonus
        return round(s, 2)

    def _paused(self, idx):
        a, z = idx * self.bin_ms, (idx + 1) * self.bin_ms
        self.pauses = [p for p in self.pauses if p[1] > a - 3_600_000]
        return any(p0 < z and p1 > a for p0, p1 in self.pauses)

    def _close(self, idx):
        b = self.bins.pop(idx, None) or Bin(idx)
        t = idx * self.bin_ms
        self.chatter_bins.append((idx, b.chatters))
        while self.chatter_bins and self.chatter_bins[0][0] < idx - 120:
            self.chatter_bins.popleft()
        paused = self._paused(idx)
        sc = 0.0 if paused else self.score(b)
        med, pct = self.median(), self.percentile()
        warm = self.warm_until is not None and t < self.warm_until
        hot = (not paused and not warm and len(self.history) >= 12
               and sc >= pct and sc >= self.mult * med and len(b.reactors) >= self.min_reactors)

        if self.spike is None:
            if not paused:
                self._hist_add(idx, sc)
            self.recent.append((idx, hot, b, sc))
            if sum(h for _, h, _, _ in self.recent) >= self.start_hot:
                self._start_spike(med)
            elif self.pending and idx - self.pending.end_bin >= self.merge_bins:
                self._finalize(self.pending)
                self.pending = None
        else:
            sp = self.spike
            sp.absorb(b, sc, hot)
            # floor stops a spike in a near-silent chat (median 0) from never ending
            low = sc < max(self.end_ratio * sp.median, 2 * self.w[0])
            sp.low_streak = sp.low_streak + 1 if low else 0
            if sp.low_streak >= self.end_bins:
                sp.end_bin = idx - sp.low_streak + 1
                self.on_event("spike_end", {"ts": sp.end_bin * self.bin_ms, "peak": sp.peak,
                                            "hot_seconds": sp.hot_bins * self.bin_ms / 1000})
                self.spike, self.pending = None, sp
                self.recent.clear()
                self._hist_add(idx, sc)   # quiet bins belong to the baseline again
        if self.timeline is not None:
            self.timeline.append({"t": t, "score": sc, "hot": hot, "paused": paused, "warm": warm,
                                  "spike": self.spike is not None, "reactors": len(b.reactors),
                                  "median": med, "pct": pct})

    def _start_spike(self, med):
        first = next(i for i, h, _, _ in self.recent if h)
        bins = [(i, h, b, s) for i, h, b, s in self.recent if i >= first]
        self._hist_drop_from(first)
        if self.pending and first - self.pending.end_bin < self.merge_bins:
            sp = self.pending                         # merge with the previous spike
            sp.low_streak = 0
            self.pending = None
            self.on_event("spike_merge", {"ts": first * self.bin_ms})
        else:
            if self.pending:
                self._finalize(self.pending)
                self.pending = None
            sp = Spike(start_bin=first)
            sp.hold_id = f"spike-{first * self.bin_ms}"
            self.on_event("spike_start", {"ts": first * self.bin_ms, "hold_id": sp.hold_id})
        if sp.start_bin == first:
            sp.median = med
        for i, h, b, s in bins:
            sp.absorb(b, s, h)
        self.spike = sp
        self.recent.clear()

    # ---- moments ---------------------------------------------------------
    def _finalize(self, sp: Spike):
        start_ms, end_ms = sp.start_bin * self.bin_ms, sp.end_bin * self.bin_ms
        prior = set()
        for i, users in self.chatter_bins:
            if sp.start_bin - 120 <= i < sp.start_bin:
                prior |= users
        hot_s = sp.hot_bins * self.bin_ms / 1000
        ratio = len(sp.reactors) / max(1, len(prior))
        dominant = sp.groups.most_common(1)[0][0] if sp.groups else "ordinary"
        top = [{"text": sp.display.get(k, k), "count": n} for k, n in sp.texts.most_common(5)]
        mom = {
            "id": f"{start_ms}",
            "start_ms": start_ms, "end_ms": end_ms,
            "peak_ms": sp.peak_bin * self.bin_ms + self.bin_ms // 2,
            "peak_score": sp.peak, "hot_seconds": hot_s,
            "unique_reactors": len(sp.reactors), "unique_chatters_10m": len(prior),
            "final_score": round(sp.peak * hot_s * min(ratio, 1.0), 1),
            # how far above normal chat went (decides clip length; floor for near-silent chats)
            "intensity": round(sp.peak / max(sp.median, 2 * self.w[0]), 2),
            "dominant": dominant, "groups": dict(sp.groups), "top_messages": top,
            "hold_id": sp.hold_id,
        }
        # ---- rate limits
        while self.clip_starts and self.clip_starts[0] < start_ms - 3_600_000:
            self.clip_starts.popleft()
        reason = None
        if len(self.clip_starts) >= self.max_per_hour:
            reason = f"hourly cap ({self.max_per_hour}/h)"
        elif (self.last_clip and start_ms < self.last_clip["end_ms"] + self.cooldown_ms
              and sp.peak < self.override * self.last_clip["peak"]):
            reason = "cooldown"
        if reason:
            mom["rejected"] = reason
            self.rejected.append(mom)
            self.on_event("moment_rejected", mom)
            return
        self.clip_starts.append(start_ms)
        self.last_clip = {"end_ms": end_ms, "peak": sp.peak}
        self.moments.append(mom)
        self.on_event("moment", mom)


# ============================================================= live loop ====
def main():
    import argparse
    from common import (JsonlTail, holds_dir, load_config, read_jsonl, run_main,
                        setup_logging, utc_iso, write_json_atomic)

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    args = ap.parse_args()
    cfg = load_config(args.config)
    log = setup_logging("detector", cfg)
    p = cfg["paths"]
    delay = cfg["stream"]["stream_delay"]
    pre = cfg["clip"]["pre_seconds"]
    live = {"on": False}

    def on_event(kind, d):
        if not live["on"]:
            return                      # rebuilding the baseline from old chat
        ts = d.get("ts", d.get("start_ms", 0)) / 1000
        if kind == "spike_start":
            # tell the recorder to keep video from here (minus pre-roll and delay)
            write_json_atomic(holds_dir(cfg) / f"{d['hold_id']}.json",
                              {"from": ts - pre - delay - 10, "created": time.time()})
            log.info("spike start %s", utc_iso(ts))
        elif kind == "spike_end":
            log.info("spike end   %s peak=%.1f hot=%ss", utc_iso(ts), d["peak"], d["hot_seconds"])
        elif kind == "spike_merge":
            log.info("spike merged into previous moment at %s", utc_iso(ts))
        elif kind == "moment":
            write_json_atomic(p["queue_dir"] / f"{d['id']}.json", d)
            log.info("MOMENT queued %s peak=%.1f final=%.1f %s reactors=%d",
                     utc_iso(d["start_ms"] / 1000), d["peak_score"], d["final_score"],
                     d["dominant"], d["unique_reactors"])
        elif kind == "moment_rejected":
            (holds_dir(cfg) / f"{d['hold_id']}.json").unlink(missing_ok=True)
            log.info("moment skipped (%s) %s peak=%.1f", d["rejected"],
                     utc_iso(d["start_ms"] / 1000), d["peak_score"])
        elif kind == "warmup":
            log.info("warm-up %d min (%s)", cfg["detect"]["warmup_minutes"], d["reason"])
        elif kind == "reconnect":
            log.info("chat reconnected after %.0fs; baseline kept", d["gap_ms"] / 1000)
        elif kind == "pause":
            log.info("scoring paused %ds (%s)", d["seconds"], d["reason"])

    det = Detector(cfg, on_event)

    # Rebuild the baseline from the last 30 min of chat so a restart isn't blind.
    now_ms = int(time.time() * 1000)
    hist_ms = cfg["detect"]["history_minutes"] * 60_000
    tail = JsonlTail(p["chat_log"])
    old = [m for m in tail.read_new() if m.get("ts", 0) >= now_ms - hist_ms]
    for m in old:
        det.add(m)
        det.close_until(m["ts"] - 3000)
    det.close_until(now_ms - 3000)
    if det.spike:                         # don't resume a half-seen spike
        det.spike = None
    det.pending = None
    if not old or old[0]["ts"] > now_ms - det.warmup_ms:
        det.warm_until = (old[0]["ts"] if old else now_ms) + det.warmup_ms
    live["on"] = True
    log.info("detector running; baseline rebuilt from %d old messages (%d bins)",
             len(old), len(det.history))

    seen_sessions = len([e for e in read_jsonl(p["buffer_dir"] / "index.jsonl")
                         if e.get("type") == "session_start"])
    last_hb = time.time()
    while True:
        for m in tail.read_new():
            det.add(m)
        # new broadcast after a long gap -> fresh baseline + warm-up
        sess = [e for e in read_jsonl(p["buffer_dir"] / "index.jsonl")
                if e.get("type") == "session_start"]
        for e in sess[seen_sessions:]:
            if e.get("gap_seconds") is None or e["gap_seconds"] > 300:
                det.flush()
                det.reset_baseline(int(e["start"] * 1000))
                log.info("new broadcast detected; warm-up %d min", cfg["detect"]["warmup_minutes"])
        seen_sessions = len(sess)
        det.close_until(int(time.time() * 1000) - 3000)
        if time.time() - last_hb > 600:
            log.info("heartbeat: baseline median=%.1f p%d=%.1f bins=%d",
                     det.median(), det.pct, det.percentile(), len(det.history))
            last_hb = time.time()
        time.sleep(1)


if __name__ == "__main__":
    from common import run_main
    run_main(main, "detector")
