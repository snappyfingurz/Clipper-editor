"""screen_events.py — game events read off the screen (OCR), second by second. Any game.

Looks at the stream picture once every [events] ocr_every seconds and reports:
  banner  BIG text appeared in text_box: games announce their big moments that way, whatever
          the game ("VICTORY", "YOU DIED", "ELIMINATED", "FAILED", "LEVEL UP"...). No word
          list needed. Stream alerts ("X just subscribed!") are ignored.
  text    a banner that matches [events] keywords: known moment words get their own weight
          (and "died"/"defeat"-type words make the clip read as a fail, others as a win)
  counter a number in counter_box (money, score, coins, kills...) jumped by at least counter_jump
  box     something lit up in one of watch_boxes (e.g. a game's wanted/alert icons)

Only areas whose picture changed are read, so a calm stretch costs almost nothing.
Big game messages: text finder + reader on text_box (~0.1 s). Counter: reader only (~0.01 s).

Needs: numpy + rapidocr + onnxruntime (python -m pip install rapidocr onnxruntime).
Game text differs per game, so set the boxes and keywords from the channel's real
stream: `python screen_events.py clip.mp4` prints what it reads every second.
"""
from __future__ import annotations

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import difflib
import logging
import re
import subprocess
from functools import lru_cache

W, H = 960, 540                                   # frames are read at this size

# Big moment words across popular games, with weights. Any OTHER big banner still counts
# (weight banner_weight), so this list only ranks known moments higher.
DEFAULT_KEYWORDS = {
    # fails / deaths
    "failed": 3, "wasted": 3, "busted": 3, "you died": 3, "game over": 3, "defeat": 3,
    "eliminated": 2, "knocked out": 2, "you lost": 2,
    # Souls-likes: "ENEMY FELLED", "DEMIGOD FELLED", "GREAT ENEMY FELLED"
    "felled": 3,
    # wins / big plays
    "victory royale": 3, "victory": 3, "winner": 3, "champion": 3, "you win": 3,
    "mission passed": 2, "mission complete": 2, "new record": 2, "penta kill": 3, "quadra kill": 2,
    "level up": 1,
}
# keyword words that make a moment read as a fail ("agitated"); the rest read as a win ("wow")
FAIL_WORDS = ("fail", "wasted", "busted", "died", "dead", "game over", "defeat", "eliminat",
              "knocked", "lost")
# big text that is a stream alert / overlay, not the game
DEFAULT_IGNORE = ["subscribed", "subscriber", "followed", "follower", "donated", "donation", "cheered",
                  "bits", "raid", "raiding", "gifted", "tip", "thank you", "thanks for", "member",
                  "superchat", "super chat", "brb", "be right back", "starting soon", "stream ending",
                  "hype train", "sponsor"]


def available() -> str | None:
    import importlib.util
    for mod in ("numpy", "rapidocr", "onnxruntime"):
        if importlib.util.find_spec(mod) is None:
            return f"{mod} is not installed (python -m pip install rapidocr onnxruntime)"
    return None


def settings(cfg: dict) -> dict:
    e = cfg.get("events", {})
    # keywords replaces the built-in list; extra_keywords adds a game's own words to it
    kws = dict(e.get("keywords") or DEFAULT_KEYWORDS)
    kws.update(e.get("extra_keywords") or {})
    return {"every": float(e.get("ocr_every", 1)),
            "text_box": e.get("text_box") or [0.1, 0.2, 0.8, 0.55],
            "keywords": {k.lower(): float(v) for k, v in kws.items()},
            "banners": bool(e.get("banners", True)),          # any big new text = an event
            "banner_weight": float(e.get("banner_weight", 1.5)),
            "ignore": [w.lower() for w in (e.get("ignore_words") or DEFAULT_IGNORE)],
            # game banners are big and centred (GTA VI "FAILED" ~20% of the frame height, Elden
            # Ring "DEMIGOD FELLED" ~8%); HUD text is small (~3-5%) or at the sides, subtitles
            # sit below text_box
            "min_text_height": float(e.get("min_text_height", 0.07)),
            "centred": bool(e.get("banners_centred", True)),
            # a number on screen (money, score, coins, kills...); money_box/money_jump = older names
            "money_box": e.get("counter_box") or e.get("money_box") or [],
            "money_jump": float(e.get("counter_jump", e.get("money_jump", 50_000))),
            "watch_boxes": e.get("watch_boxes") or [],
            "threads": int(e.get("threads", 2))}


# ------------------------------------------------------------------- ocr ----
@lru_cache(maxsize=2)
def _engine(det: bool, threads: int):
    from rapidocr import RapidOCR
    params = {"Global.use_cls": False, "EngineConfig.onnxruntime.intra_op_num_threads": threads}
    if det:
        params.update({"Det.limit_side_len": 480, "Det.limit_type": "max"})
    eng = RapidOCR(params=params)
    logging.getLogger("RapidOCR").setLevel(logging.ERROR)
    return eng


def read_text(img, find: bool, threads: int = 2, min_height: float = 0, centred: bool = False) -> list[str]:
    """Text in an image. find=True: locate text anywhere in it first (several lines), keeping
    only lines at least `min_height` pixels tall, and with centred=True only lines whose middle
    is in the middle half of the image (games centre their big announcements; HUD text sits at
    the sides). find=False: the image is one line of text (fast)."""
    eng = _engine(find, threads)
    if not find:
        r = eng(img, use_det=False, use_cls=False)
        return [t for t, s in zip(r.txts or [], r.scores or []) if t and s >= 0.5]
    r = eng(img)
    boxes = r.boxes if r.boxes is not None else [None] * len(r.txts or [])
    width = img.shape[1]
    out = []
    for t, s, b in zip(r.txts or [], r.scores or [], boxes):
        ok = True
        if b is not None:
            ok = (max(p[1] for p in b) - min(p[1] for p in b)) >= min_height
            mid = (max(p[0] for p in b) + min(p[0] for p in b)) / 2 / width
            ok = ok and (not centred or 0.25 <= mid <= 0.75)
        if t and s >= 0.5 and ok:
            out.append(t)
    return out


def crop(img, box):
    x, y, w, h = box
    hh, ww = img.shape[:2]
    return img[int(y * hh):int((y + h) * hh), int(x * ww):int((x + w) * ww)]


def _small_gray(img):
    import numpy as np
    g = img.mean(axis=2) if img.ndim == 3 else img
    sy, sx = max(1, g.shape[0] // 24), max(1, g.shape[1] // 32)
    return np.asarray(g[::sy, ::sx], dtype=np.float32)


def changed(prev, cur, limit: float) -> bool:
    import numpy as np
    return prev is None or prev.shape != cur.shape or float(np.abs(prev - cur).mean()) > limit


# --------------------------------------------------------------- matching ----
# letters OCR mixes up in chunky game fonts -> one spelling ("WASTFD" = "WASTED")
CONFUSABLE = str.maketrans({"5": "s", "0": "o", "1": "i", "l": "i", "|": "i", "!": "i", "f": "e",
                            "8": "b", "6": "g", "2": "z", "4": "a", "7": "t", "3": "e"})


def _norm(s: str) -> str:
    s = s.lower().translate(CONFUSABLE)
    return " ".join(re.sub(r"[^a-z ]+", " ", s).split())


def match_keywords(texts: list[str], keywords: dict[str, float]) -> list[tuple[str, float]]:
    """Keywords found in the read text. Letters OCR often confuses count as the same letter
    ("WASTFD", "BU5TED"); otherwise a word must match exactly, so "WAITED" isn't "WASTED".
    Phrases of 10+ letters may also be off by one letter ("MISSlON PASSED")."""
    words = _norm(" ".join(texts)).split()
    found = []
    for kw, weight in keywords.items():
        k = _norm(kw)
        n = len(k.split())
        grams = [" ".join(words[i:i + n]) for i in range(len(words) - n + 1)]
        if k in grams or (len(k) >= 10 and any(
                difflib.SequenceMatcher(None, k, g).ratio() >= 0.9 for g in grams)):
            found.append((kw, weight))
    # "VICTORY ROYALE" is one moment: drop "victory" when the longer phrase matched too
    names = [_norm(k) for k, _ in found]
    return [(k, w) for k, w in found
            if not any(n != _norm(k) and f" {_norm(k)} " in f" {n} " for n in names)]


def is_fail(word: str) -> bool:
    return any(f in word.lower() for f in FAIL_WORDS)


def banner_texts(texts: list[str], ignore: list[str]) -> list[str]:
    """Big texts that can be a game banner: 3+ letters, mostly letters (not a timer or a
    score), and not a stream alert ("X just subscribed!")."""
    out = []
    for t in texts:
        letters = sum(c.isalpha() for c in t)
        low = t.lower()
        if letters >= 3 and letters >= 0.6 * len(t.replace(" ", "")) and not any(w in low for w in ignore):
            out.append(" ".join(t.split()))
    return out


def parse_counter(texts: list[str]) -> int | None:
    """The number in a counter box: money ("$1,234,567", OCR may read $ as S), a score,
    coins, kills... A $-amount wins; otherwise the longest number."""
    best = None
    for t in texts:
        m = re.search(r"\$\s?-?\s?(\d[\d,. ]{0,15})", t.replace("S", "$", 1) if t[:1] == "S" else t)
        if m and re.sub(r"\D", "", m.group(1)):
            return int(re.sub(r"\D", "", m.group(1)))
        for g in re.findall(r"\d[\d,. ]{0,15}\d|\d", t):
            digits = re.sub(r"\D", "", g)
            if best is None or len(digits) > len(best):
                best = digits
    return int(best) if best else None


parse_money = parse_counter     # older name


def bright_share(img) -> float:
    import numpy as np
    g = img.max(axis=2) if img.ndim == 3 else img
    return float((g > 200).mean()) if g.size else 0.0


# ---------------------------------------------------------------- reading ----
class ScreenWatcher:
    """Feed frames in time order; returns events per frame. Keeps state across chunks
    (last money value, what each box looked like) so a live stream is one long story."""

    def __init__(self, cfg: dict):
        self.s = settings(cfg)
        self.prev = {}
        self.money = None           # confirmed counter value
        self.money_cand = None      # (value, seen_once_at) waiting for a second read
        self.box_level = {}
        self.text_seen = {}         # keyword -> last time it was reported (no repeats)

    def reset(self):
        self.prev.clear()
        self.money = self.money_cand = None
        self.box_level.clear()
        self.text_seen.clear()

    def feed(self, t: float, frame) -> list[dict]:
        s, ev = self.s, []
        # big game messages
        band = crop(frame, s["text_box"])
        small = _small_gray(band)
        if changed(self.prev.get("text"), small, 4.0):
            texts = banner_texts(read_text(band, True, s["threads"], s["min_text_height"] * frame.shape[0],
                                           s["centred"]), s["ignore"])
            known = match_keywords(texts, s["keywords"])
            if known:
                found = [("text", kw, w) for kw, w in known]
            elif s["banners"]:
                found = [("banner", txt, s["banner_weight"]) for txt in texts]
            else:
                found = []
            for kind, what, w in found:
                key = _norm(what)
                if t - self.text_seen.get(key, -1e9) > 10:         # one event per appearance
                    ev.append({"t": t, "kind": kind, "what": what, "weight": w})
                self.text_seen[key] = t
        self.prev["text"] = small
        # counter: any new value must be read twice in a row before it's trusted
        # (one misread digit would otherwise look like a huge jump and back)
        if s["money_box"]:
            mb = crop(frame, s["money_box"])
            small = _small_gray(mb)
            if changed(self.prev.get("money"), small, 2.0) or self.money_cand:
                v = parse_counter(read_text(mb, False, s["threads"]))
                if v is not None and v != self.money:
                    if self.money_cand and self.money_cand[0] == v:
                        if self.money is not None and abs(v - self.money) >= s["money_jump"]:
                            ev.append({"t": self.money_cand[1], "kind": "counter", "what": v - self.money,
                                       "weight": 2.0 if abs(v - self.money) >= 4 * s["money_jump"] else 1.0})
                        self.money, self.money_cand = v, None
                    else:
                        self.money_cand = (v, t)
                elif v is not None:
                    self.money_cand = None                 # read the trusted value again
            self.prev["money"] = small
        # watched boxes: something bright appeared (e.g. a HUD icon or alert lighting up)
        for b in s["watch_boxes"]:
            lvl = bright_share(crop(frame, b["box"]))
            before = self.box_level.get(b["name"])
            if before is not None and lvl - before >= float(b.get("rise", 0.05)):
                ev.append({"t": t, "kind": "box", "what": b["name"], "weight": float(b.get("weight", 1))})
            self.box_level[b["name"]] = lvl
        return ev


def frames(ffmpeg: str, src: str, every: float, start: float | None = None, dur: float | None = None,
           headers: list[str] | None = None):
    """Yield (seconds_from_start, BGR frame W x H) every `every` seconds of a file or URL."""
    import numpy as np
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *(headers or [])]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    cmd += ["-i", src]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-an", "-vf", f"fps=1/{every},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    import tempfile
    import threading
    err = tempfile.TemporaryFile()                   # ffmpeg's error text (a file: can't fill up a pipe)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
    # never wait forever on a stalled download: kill ffmpeg after a generous, bounded time
    guard = threading.Timer(120 + 3 * dur if dur is not None else 3600, p.kill)
    guard.daemon = True
    guard.start()
    size, k = W * H * 3, 0
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield k * every, np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3)
            k += 1
        p.wait()
        if k == 0 and p.returncode:                  # nothing read: say why, don't look "calm"
            err.seek(0)
            raise RuntimeError(f"ffmpeg read no video (exit {p.returncode}): "
                               f"{err.read().decode(errors='replace').strip()[-300:]}")
    finally:
        guard.cancel()
        p.stdout.close()
        p.kill()
        p.wait()
        err.close()


def analyze(cfg: dict, src: str, start: float | None = None, dur: float | None = None,
            headers: list[str] | None = None, watcher: ScreenWatcher | None = None) -> list[dict]:
    """All screen events in a file / URL (optionally a part of it); t = seconds from start."""
    w = watcher or ScreenWatcher(cfg)
    out = []
    for t, f in frames(cfg["tools"]["ffmpeg"], src, w.s["every"], start, dur, headers):
        out += w.feed(t, f)
    return out


if __name__ == "__main__":
    import sys

    from common import load_config
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    why = available()
    if why:
        sys.exit(why)
    cfg = load_config(sys.argv[2] if len(sys.argv) > 2 else None)
    st = settings(cfg)
    for t, f in frames(cfg["tools"]["ffmpeg"], sys.argv[1], st["every"]):
        texts = read_text(crop(f, st["text_box"]), True, st["threads"])
        money = read_text(crop(f, st["money_box"]), False, st["threads"]) if st["money_box"] else []
        print(f"{t:6.0f}s  text box: {texts}" + (f"   counter box: {money}" if st["money_box"] else ""))
