"""hooks.py: hook + title ideas for a clip, worked out from what's actually in it (offline).

Uses two things from the clip itself:
  * what the streamer says (the captions / transcript), and
  * how loud it gets: the loudest stretch is usually the reaction everyone clips it for.
From those it picks the punchiest line said around the peak, works out the mood
(funny, shocked, angry, hype...) and the topic (cops, robbery, crash...), and builds
hooks/titles from that. Nothing is sent anywhere.
"""
from __future__ import annotations

import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")    # numpy reserves ~30 MB per CPU thread otherwise (600+ MB here)

import re
import subprocess
import zlib
from pathlib import Path

import numpy as np

import make_shorts as ms

MOOD_WORDS = {
    "laugh": r"\b(ha(ha)+|ah(ah)+|lmao+|lol|i'?m dying|i can'?t breathe|hilarious|so funny|i'?m crying)\b"
             r"|\(laugh|\[laugh",
    "wow": r"\b(no way|what the|how did|holy|oh my god|omg|insane|crazy|wow|are you serious|look at (this|that)"
           r"|unbelievable|what\?)\b",
    "agitated": r"\b(stop|help|why|oh no|no no|what are you doing|get out|run|go go|come on|are you kidding)\b"
                r"|f\*ck|sh\*t|fuck|shit",
    "hype": r"\b(let'?s go+|yes+|we did it|easy|clutch|gg|let'?s get it|we'?re rich)\b",
    "spicy": r"\b(ayo|sus|down bad|rizz|she'?s fine|baby)\b",
}

TOPICS = [   # what the clip is about -> hooks that say so ({S} = who it's about)
    (r"\b(cops?|police|sheriff|swat|wanted level|wanted)\b",
     ["{S} vs the cops in GTA 6", "The cops were NOT ready for {S}", "This police chase got out of hand"]),
    (r"\b(bank|heist|rob|robbing|robbed|robbery|steal|stole|stealing)\b",
     ["{S} tried to rob the bank…", "This heist did NOT go to plan", "Worst robbery in GTA 6 history"]),
    (r"\b(jail|prison|arrest|arrested|handcuff\w*|busted)\b",
     ["{S} is going to jail", "{S} got arrested for THIS"]),
    (r"\b(crash|crashed|wreck\w*|flipped|car|drive|driving|traffic)\b",
     ["{S} cannot drive in GTA 6", "This drive went horribly wrong", "{S} behind the wheel is dangerous"]),
    (r"\b(gun|shoot|shot|shooting|bullets?)\b",
     ["{S} pulled out the gun…", "Things escalated quickly"]),
    (r"\b(plane|helicopter|heli|boat|jet|parachute)\b",
     ["{S} should not be flying", "This flight went so wrong"]),
    (r"\b(money|cash|rich|broke|dollars?|bag)\b",
     ["{S} is chasing the bag in GTA 6", "{S} went broke in GTA 6"]),
    (r"\b(fight|punch\w*|beat|knock\w* out|jumped)\b",
     ["{S} picked the wrong fight", "{S} got jumped in GTA 6"]),
    (r"\b(date|girlfriend|wife|marry|kiss|rizz)\b",
     ["{S} tried to rizz in GTA 6", "This date did NOT go well"]),
]

QUOTE_HOOKS = {   # hooks that use the quote
    "laugh": ['{S} really said "{q}"', 'When {S} said "{q}"'],
    "agitated": ['{S} lost it: "{q}"', '"{q}" – {S} was NOT ready'],
    "wow": ['{S} could not believe it: "{q}"', '"{q}"'],
    "spicy": ['Ayo… "{q}"', '{S}: "{q}"'],
    "hype": ['{S}: "{q}"', '"{q}" – {S}'],
    "loud": ['{S} screaming "{q}"', '"{q}"'],
}
TITLE_QUOTE = {
    "laugh": ['{N}: "{q}"', 'When {N} said "{q}"'],
    "agitated": ['{N} lost it: "{q}"', '"{q}" – {N}'],
    "wow": ['{N} could not believe it: "{q}"', '"{q}" – {N}'],
    "spicy": ['Ayo {N}: "{q}"', '"{q}" – {N}'],
    "hype": ['{N}: "{q}"', '"{q}" – {N}'],
    "loud": ['{N} screaming "{q}"', '"{q}" – {N}'],
}
FILLER_ONLY = re.compile(r"^(yeah|yes|okay|ok|no|oh|uh|um|hmm|right|so|and|like|bro|dude)[\s,.!?]*$", re.I)


# ----------------------------------------------------------------- audio ----
def loudness(ffmpeg: str, video: Path, hop: float = 0.25) -> np.ndarray:
    """Loudness (dB, smoothed) every `hop` seconds of the clip's audio."""
    raw = subprocess.run([ffmpeg, "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "f32le", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, np.float32)
    n = int(8000 * hop)
    k = len(a) // n
    if k == 0:
        return np.zeros(0)
    rms = np.sqrt((a[:k * n].reshape(k, n).astype(np.float64) ** 2).mean(1) + 1e-10)
    db = 20 * np.log10(rms)
    # ~1 s smoothing; pad with the edge values (padding with 0 dB would make the ends look loudest)
    return np.convolve(np.pad(db, (2, 1), mode="edge"), np.ones(4) / 4, mode="valid")


def peak_info(db: np.ndarray, hop: float = 0.25) -> tuple[float, np.ndarray, float]:
    """(time of the loudest moment, loudness scaled 0..1 per step, how much the peak stands out in dB)."""
    if not len(db):
        return 0.0, db, 0.0
    lo, hi = np.percentile(db, 30), np.percentile(db, 99)
    norm = np.clip((db - lo) / max(1e-6, hi - lo), 0, 1)
    return float(np.argmax(db) * hop), norm, float(hi - np.median(db))


# ------------------------------------------------------------ transcript ----
def sentences(caps) -> list[tuple[float, float, str]]:
    """Captions are short chunks: join them back into sentences, keeping their times."""
    out, cur, t0 = [], [], 0.0
    for a, b, t in caps:
        for w in t.split():
            if not cur:
                t0 = a
            cur.append(w)
            if re.search(r"[.!?]$", w) or len(cur) >= 14:
                out.append((t0, b, " ".join(cur)))
                cur = []
    if cur:
        out.append((t0, caps[-1][1], " ".join(cur)))
    pieces = []        # long sentences: also try their comma-separated parts
    for a, b, s in out:
        pieces.append((a, b, s))
        if len(s.split()) > 9 and "," in s:
            pieces += [(a, b, p.strip()) for p in s.split(",") if p.strip()]
    return pieces


def best_quotes(caps, peak_t: float, norm: np.ndarray, hop: float, n: int = 3) -> list[str]:
    """The punchiest short lines, favouring loud ones said around the reaction peak."""
    scored = []
    for a, b, raw in sentences(caps):
        if ms.BLOCK.search(raw) or FILLER_ONLY.match(raw.strip()):
            continue
        q = ms.clean_quote(raw)
        words = q.split()
        if not 2 <= len(words) <= 9 or len(q) > 48:
            continue
        i0, i1 = int(a / hop), max(int(a / hop) + 1, int(b / hop))
        loud = float(norm[i0:i1].mean()) if len(norm) and i0 < len(norm) else 0.0
        score = (1.0 + 2 * bool(re.search(r"[!?]", raw)) + 2 * bool(ms.PUNCHY.search(raw))
                 + (len(words) <= 6) + 3 * loud + 1.5 * (peak_t - 10 <= a <= peak_t + 3)
                 - (len(words) == 2) * 1.0)
        scored.append((score, q))
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, q in scored:
        if q.lower() not in {o.lower() for o in out}:
            out.append(q)
        if len(out) >= n:
            break
    return out


def detect_mood(caps, peak_t: float, stands_out: float) -> str:
    """Which kind of moment it is, from the words (counted double near the peak)."""
    scores = {m: 0.0 for m in MOOD_WORDS}
    for a, b, t in caps:
        w = 2.0 if peak_t - 10 <= a <= peak_t + 4 else 1.0
        for m, pat in MOOD_WORDS.items():
            scores[m] += w * len(re.findall(pat, t, re.I))
    best = max(scores, key=scores.get)
    if scores[best] >= 1:
        return best
    return "loud" if stands_out > 15 else "hype"


def topic_hooks(caps) -> list[str]:
    text = " ".join(t for _, _, t in caps)
    hits = []
    for pat, hooks in TOPICS:
        c = len(re.findall(pat, text, re.I))
        if c:
            hits.append((c, hooks))
    hits.sort(key=lambda x: -x[0])
    return [h for _, hooks in hits[:2] for h in hooks]


# ----------------------------------------------------------------- ideas ----
def suggest(ffmpeg: str, video: Path, caps, name: str = "", seed: int = 0) -> dict:
    """Hook, emoji and title ideas for this clip. `seed` shuffles which templates are used."""
    hop = 0.25
    db = loudness(ffmpeg, video, hop)
    peak_t, norm, stands_out = peak_info(db, hop)
    mood = detect_mood(caps, peak_t, stands_out)
    quotes = best_quotes(caps, peak_t, norm, hop)
    who = name.strip() or "Bro"
    rot = zlib.crc32(video.name.encode()) + seed

    def pick(opts, k=1):
        return [opts[(rot + i) % len(opts)] for i in range(min(k, len(opts)))] if opts else []

    hooks = []
    if quotes:
        hooks.append(f'"{quotes[0]}"')
        hooks += [t.format(S=who, q=quotes[0]) for t in pick(QUOTE_HOOKS.get(mood, QUOTE_HOOKS["hype"]))]
    hooks += [h.format(S=who) for h in pick(topic_hooks(caps), 2)]
    hooks += [h.format(S=who) for h in pick(ms.HOOK_TPL.get(mood, ms.HOOK_TPL["hype"]), 2)]
    if len(quotes) > 1:
        hooks.append(f'"{quotes[1]}"')

    titles = []
    emo = ms.EMOJI.get(mood, ms.EMOJI["hype"])
    if quotes:
        titles += [t.format(N=who, q=quotes[0]) + emo for t in pick(TITLE_QUOTE.get(mood, TITLE_QUOTE["hype"]))]
    titles += [h.format(S=who) + emo for h in pick(topic_hooks(caps), 1)]
    titles += [t.format(N=who) + emo for t in pick(ms.GTA_TPL.get(mood, ms.GTA_TPL["hype"]), 2)]

    def dedup(xs):
        seen, out = set(), []
        for x in xs:
            if x.lower() not in seen:
                seen.add(x.lower())
                out.append(x)
        return out

    emojis = ms.HOOK_EMOJI.get(mood, ms.HOOK_EMOJI["hype"])
    return {"mood": mood, "peak": round(peak_t, 2), "quotes": quotes,
            "hooks": dedup(hooks)[:6], "titles": dedup(titles)[:4],
            "emoji": emojis[rot % len(emojis)], "emojis": emojis,
            "has_words": bool(caps)}
