#!/usr/bin/env python3
"""make_shorts.py — turn finished clips into ready-to-post 1080x1920 shorts.

Layout (like the popular GTA clip pages):
    top    : the streamer's webcam, blown up to full width
    seam   : a big title ("Lacy had chat crying") over the join
    bottom : the gameplay (the part of the screen beside the webcam)
    lower  : the spoken-word captions from the clip's .srt
Output:  ready to upload\\<Streamer>\\<Streamer> 2026-11-19 2143 - <title>.mp4
         + a .txt next to it with the post caption, hashtags and @mention.

Each channel's [shorts] section (in its config.toml) sets the display name,
where the webcam is, and the campaign hashtags. Clips are only made once:
"ready to upload\\<Streamer>\\.done.txt" remembers them, so you can delete or
move a short after posting it and it won't come back.

    python make_shorts.py            # make every missing short once, newest first
    python make_shorts.py --watch    # keep going: check for new clips every minute
    python make_shorts.py --only lacy --limit 3
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

try:
    from common import ROOT, load_config, setup_logging
except ImportError:          # used on its own by editor.py (no clip-watcher pipeline next to it)
    ROOT = Path(__file__).resolve().parent
    load_config = setup_logging = None

OUT_ROOT = ROOT / "ready to upload"
W, H = 1080, 1920

TITLES = {
    "laugh": ["{N} had chat crying", "Chat could NOT stop laughing at {N}", "{N} broke chat with this one",
              "{N} can't be serious", "Bro {N} is actually crazy"],
    "wow": ["Chat could not believe what {N} just did", "NO WAY {N} just did that", "{N} pulled this off?!",
            "Bro {N} really did that"],
    "agitated": ["{N} was NOT ready for this", "{N}… what just happened?!", "This went horribly wrong for {N}",
                 "{N} lost it"],
    "hype": ["{N} gets the W", "Chat went crazy for {N}", "{N}'s best moment of the stream", "{N} cooked here"],
    "spicy": ["Chat was NOT ready for {N}", "Ayo {N}", "{N} broke chat with this one", "{N} had chat down bad"],
    "lw": ["W or L {N}?", "Chat gave {N} the W", "{N} took a HUGE W", "Chat's verdict on {N} was instant"],
    "emote": ["Chat went full emote mode for {N}", "The emote wall says it all", "{N} broke chat"],
    "cam": ["Wait for it… {N}", "{N} on cam", "{N} had to do it on stream"],
    "loud": ["{N} could NOT hold it in", "{N} lost it here", "This got LOUD"],
}


# ------------------------------------------------------------------ text ----
def plain(s: str) -> str:
    """Drop emoji/symbols libass can't draw in colour; keep letters, digits, punctuation."""
    s = "".join(ch for ch in s if ord(ch) < 0x2000 or ch in "…’‘“”—–")
    return re.sub(r"\s+", " ", s).strip()


def make_title(m: dict, name: str) -> str:
    opts = TITLES.get(m.get("dominant"), TITLES["hype"])
    return opts[zlib.crc32(m["name"].encode()) % len(opts)].format(N=name)


# ---------------------------------------------------- context-aware titles ----
# Lines containing any of these are never used as a title (slurs, cruel or sensitive
# topics, explicit stuff): the campaigns ban negative portrayals, one strike = banned.
BLOCK = re.compile(r"nig+|n[i1]gg|fag|retard|r[e3]tard|down syndrome|autis|rape|suicid|kill (your|my|him|her)self"
                   r"|\bkys\b|cancer|tits|titties|boob|dick|pussy|cock|cum\b|porn|sex|nazi|hitler|whore|slut"
                   r"|terroris|isis|horny|naked|nude|strip|"
                   # insults aimed at the streamer = negative portrayal (campaign ban)
                   r"fat\b|fatty|fatass|ugly|stupid|idiot|dumb|moron|trash|garbage|loser|bald|"
                   r"cringe|clown|bozo|ratio|fell off|washed|annoying|shut up|stfu|hate (you|him|her|lacy)|"
                   r"worst|sucks|pathetic|weird(o)?\b|creep|\bgay\b|tranny|midget|cripple|kill you|die\b|dead body|shoot (him|her|you)",
                   re.I)
CENSOR = [(re.compile(r"fuck", re.I), "f*ck"), (re.compile(r"shit", re.I), "sh*t"),
          (re.compile(r"bitch", re.I), "b*tch"), (re.compile(r"\bass\b", re.I), "a**")]
PUNCHY = re.compile(r"oh my god|\bomg\b|no way|\bwhat\b|\bwait\b|\bwhy\b|\bbro\b|\bnah\b|\bhell\b|\bholy\b|"
                    r"\bdude\b|\bstop\b|\bhelp\b|\bno+\b|\byo+\b|let'?s go|\bwow\b|i'?m sorry|i hate|i love",
                    re.I)
FILLER = re.compile(r"\b(like|um+|uh+|you know)\b[, ]*", re.I)
CHAT_SKIP = re.compile(r"@|http|clip|discord|reach|money|\d{3,}|subscribe|follow|prime|giveaway|bot\b", re.I)

QUOTE_TPL = {
    "laugh": ['{N}: "{q}"', 'Bro said "{q}"', '"{q}" – {N}', 'When {N} said "{q}"'],
    "agitated": ['{N} lost it: "{q}"', '"{q}" – {N}', '{N} was NOT ready: "{q}"'],
    "wow": ['"{q}" – {N}', '{N} could not believe it: "{q}"'],
    "spicy": ['Ayo {N}: "{q}"', '"{q}" – {N}'],
    "hype": ['{N}: "{q}"', '"{q}" – {N}'],
    "lw": ['{N}: "{q}"', '"{q}" – {N}'],
    "emote": ['{N}: "{q}"', '"{q}" – {N}'],
    "cam": ['{N}: "{q}"', '"{q}" – {N}'],
    "loud": ['{N} screaming "{q}"', '"{q}" – {N}'],
}
CHAT_TPL = ['Chat after this: "{c}"', 'Chat: "{c}"', '{N} had chat typing "{c}"']
GTA_TPL = {
    "laugh": ["{N} in GTA 6 is a different breed", "{N} vs GTA 6 is too funny", "Bro {N} really did that in GTA 6",
              "{N} is not built for GTA 6", "GTA 6 with {N} is pure comedy", "Chat could NOT breathe after this"],
    "agitated": ["GTA 6 had {N} going crazy", "{N} was NOT ready for GTA 6", "Nothing goes right for {N} in GTA 6",
                 "This is why {N} can't have nice things", "{N} vs GTA 6: GTA 6 won"],
    "wow": ["{N} found something crazy in GTA 6", "Bro {N} pulled this off in GTA 6"],
    "spicy": ["Ayo {N}", "{N} had chat down bad"],
    "lw": ["W or L {N}?", "Chat's verdict on {N} was instant"],
    "hype": ["{N} cooked in GTA 6", "{N}'s best GTA 6 moment"],
    "emote": ["Chat went full emote mode for {N}", "{N} broke chat"],
    "cam": ["Wait for it… {N}", "{N} on cam"],
    "loud": ["{N} could NOT hold it in", "{N} lost it here"],
}
EMOJI = {"laugh": " 💀", "agitated": " 😭", "wow": " 😳", "spicy": " 👀", "hype": " 🔥", "lw": " 🏆",
         "emote": " 💀", "cam": " 👀", "loud": " 😭"}


def clean_quote(s: str) -> str:
    s = FILLER.sub("", s)
    for pat, rep in CENSOR:
        s = pat.sub(rep, s)
    s = re.sub(r"\b(\w+)( \1\b)+", r"\1", s, flags=re.I)          # "oh oh oh" -> "oh"
    s = re.sub(r"(.{6,}?[!?.])(\s*\1)+", r"\1", s)                  # "Oh my god! Oh my god!" -> once
    # whisper sometimes leaves broken bits at the start ("one th Oh f*ck"): start after them
    ok_short = {"i", "a", "oh", "no", "ok", "so", "my", "me", "we", "go", "up", "it", "is", "to", "do",
                "be", "he", "in", "on", "of", "yo", "im", "us", "at", "if", "or", "an", "as", "by"}
    words = s.split()
    junk = [i for i, w in enumerate(words[:4]) if len(w.strip(",.!?")) <= 2 and w.lower().strip(",.!?") not in ok_short]
    if junk:
        words = words[junk[-1] + 1:]
        if words:
            words[0] = words[0][:1].upper() + words[0][1:]
    return re.sub(r"\s+", " ", " ".join(words)).strip(" ,.-")


def best_streamer_line(caps, peak_t: float) -> str | None:
    """Shortest punchy sentence the streamer said around the peak of the reaction."""
    near = [t for a, b, t in caps if peak_t - 15 <= a <= peak_t + 6]
    if not near:
        return None
    text = " ".join(near)
    best, best_score = None, 0.0
    for sent in re.findall(r"[^.!?]+[.!?]*", text):
        raw = sent.strip()
        if BLOCK.search(raw):
            continue
        q = clean_quote(raw)
        words = q.split()
        if not 3 <= len(words) <= 9:
            continue
        score = 1.0 + 2 * bool(re.search(r"[!?]", raw)) + 2 * bool(PUNCHY.search(raw)) + (len(words) <= 6)
        if score > best_score:
            best, best_score = q, score
    return best if best_score >= 3 else None


def best_chat_line(m: dict) -> str | None:
    """A real phrase chat spammed (not just W / LOL / emotes)."""
    for t in m.get("top_messages", []):
        s = plain(t["text"])
        words = s.split()
        shouty = sum(c.isupper() for c in s) > 0.6 * max(1, sum(c.isalpha() for c in s))
        if ((len(words) >= 3 or (shouty and len(words) >= 2)) and len(words) <= 7
                and t.get("count", 1) >= 2 and len({w.lower() for w in words}) > 1
                and not CHAT_SKIP.search(s) and not BLOCK.search(s)):
            return clean_quote(s)
    return None


HOOK_EMOJI = {   # colour emoji after the on-screen hook, picked per moment type
    "laugh": ["😭😭", "💀💀", "😂🤣", "😭💀"],
    "agitated": ["😭😭", "😳😳", "💀", "😭"],
    "wow": ["😳🤯", "🤯🤯", "😱"],
    "spicy": ["👀🥵", "🥵🥵", "👀👀", "😳👀"],
    "lw": ["🏆🔥", "💯💯", "🔥🔥"],
    "emote": ["💀💀", "😭😭"],
    "cam": ["👀👀", "👀"],
    "loud": ["😭🔊", "😱😱"],
    "hype": ["🔥🔥", "🐐🔥"],
}


def hook_emoji(m: dict) -> str:
    opts = HOOK_EMOJI.get(m.get("dominant"), HOOK_EMOJI["hype"])
    return opts[zlib.crc32((m["name"] + "emoji").encode()) % len(opts)]


EDGE = next((p for p in (Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
                         Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe")
             if p.exists()), None)


_EDGE_LOCK = threading.Lock()


def render_hook_png(text: str, emoji: str, out_png: Path, sh: dict) -> bool:
    """TikTok-style hook: bold black capitals on white rounded highlight boxes, with
    colour emoji. Drawn by Microsoft Edge (headless) because ffmpeg can't draw colour
    emoji. 1080x600 transparent PNG with the text centred. False if Edge isn't there."""
    if not EDGE:
        return False
    import html as _html
    t = _html.escape(text).replace("GTA 6", "GTA&nbsp;6")
    if emoji:
        words = t.rsplit(" ", 1)                       # keep the emoji on the same line as the last word
        t = (words[0] + " " if len(words) > 1 else "") + f"<nobr>{words[-1]}&nbsp;{emoji}</nobr>"
    size, font = sh.get("hook_size", 66), sh.get("hook_font", '"Montserrat","Proxima Nova","Segoe UI",Arial')
    page = f"""<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;background:transparent;width:{W}px;height:600px;overflow:hidden}}
body{{display:flex;align-items:center;justify-content:center}}
.t{{width:920px;text-align:center;font:700 {size}px/1.38 {font},sans-serif;color:#000;text-transform:uppercase}}
.t span{{background:#fff;padding:4px 22px;border-radius:22px;-webkit-box-decoration-break:clone;box-decoration-break:clone}}
</style></head><body><div class="t"><span>{t}</span></div></body></html>"""
    tmp_dir = Path(os.environ.get("TEMP", str(OUT_ROOT)))
    cached = tmp_dir / "clipwatch_hooks" / f"{zlib.crc32(page.encode()):08x}.png"   # same hook = same image
    with _EDGE_LOCK:              # draw one at a time
        for attempt in range(3):
            if cached.exists() and cached.stat().st_size > 0:
                break
            if attempt:
                # Edge keeps its profile locked for a moment after it exits; a run that starts in that
                # moment hands over to the closing one and draws nothing. Give it a second, try again.
                time.sleep(1.5)
            cached.parent.mkdir(parents=True, exist_ok=True)
            page_f = cached.with_suffix(".html")
            page_f.write_text(page, encoding="utf-8")
            # some launchers (Git Bash, some IDEs) set a Windows compatibility flag that makes
            # headless Edge quit without drawing anything: start Edge without it
            env = {k: v for k, v in os.environ.items() if k.upper() != "__COMPAT_LAYER"}
            try:
                subprocess.run([str(EDGE), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                                f"--user-data-dir={tmp_dir / 'clipwatch_edge'}", "--default-background-color=00000000",
                                f"--window-size={W},600", f"--screenshot={cached}", page_f.as_uri()],
                               capture_output=True, timeout=30, env=env)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                page_f.unlink(missing_ok=True)
        if not (cached.exists() and cached.stat().st_size > 0):
            return False
    shutil.copyfile(cached, out_png)
    return True


HOOK_TPL = {   # on-screen hook over the join, narrator style ("Bro found the first GTA 6 glitch")
    "laugh": ["{S} can't be serious", "{S} really said that", "I can't breathe", "{S} is a different breed",
              "{S} is NOT built for GTA 6", "This one got me"],
    "agitated": ["{S} was NOT ready", "This went wrong so fast", "{S} is losing it", "Wait for it…",
                 "GTA 6 is not fair"],
    "wow": ["No way this just happened", "{S} actually pulled this off", "{S} found something crazy in GTA 6",
            "Wait… what?"],
    "spicy": ["Ayo…", "Chat was NOT ready for this", "Why is chat like this", "Ayo, wait…"],
    "lw": ["Chat had to decide: W or L?", "Chat said W", "Massive W or huge L?"],
    "emote": ["Chat went crazy for this", "Chat broke", "The emote wall says it all"],
    "cam": ["Wait for it…", "Watch till the end", "Chat was NOT ready for this"],
    "loud": ["{S} could NOT hold it in", "Volume warning", "{S} lost it"],
    "hype": ["{S} cooked here", "This is peak GTA 6", "{S} is him"],
}


def hook_text(m: dict, subject: str, title_used_chat: bool) -> str:
    """Short on-screen hook. A phrase chat SHOUTED makes the best hook; otherwise a
    narrator line for the reaction type. Always different from the file/post title."""
    if not title_used_chat:
        c = best_chat_line(m)
        if c and sum(ch.isupper() for ch in c) > 0.6 * max(1, sum(ch.isalpha() for ch in c)):
            return c
    dom = m.get("dominant", "hype")
    tpl = HOOK_TPL.get(dom, HOOK_TPL["hype"])
    h = zlib.crc32((m["name"] + "hook").encode())
    return tpl[h % len(tpl)].format(S=subject)


def context_title(m: dict, name: str, caps, delay: float) -> str:
    """Catchy title built from what happened: the streamer's line near the peak,
    else a phrase chat spammed, else a GTA-flavoured line for the reaction type."""
    dom = m.get("dominant", "hype")
    h = zlib.crc32(m["name"].encode())
    start = (m.get("video_ranges") or [[m["start_ms"] / 1000 - delay]])[0][0]
    peak_t = m.get("peak_ms", m["start_ms"]) / 1000 - delay - start
    q = best_streamer_line(caps, peak_t)
    if q:
        tpl = QUOTE_TPL.get(dom, QUOTE_TPL["hype"])
        title = tpl[h % len(tpl)].format(N=name, q=q)
    elif (c := best_chat_line(m)):
        title = CHAT_TPL[h % len(CHAT_TPL)].format(N=name, c=c)
    else:
        tpl = GTA_TPL.get(dom, GTA_TPL["hype"])
        title = tpl[h % len(tpl)].format(N=name)
    return title + EMOJI.get(dom, "")


def safe_filename(s: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", plain(s)).strip(" .")[:90]


def srt_events(path: Path) -> list[tuple[float, float, str]]:
    if not path.exists():
        return []
    out = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="replace").strip()):
        lines = block.strip().splitlines()
        tl = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if tl is None:
            continue
        a, b = [x.strip() for x in lines[tl].split("-->")]
        txt = plain(" ".join(lines[tl + 1:]))
        if txt:
            out.append((srt_time(a), srt_time(b), txt))
    return out


def srt_time(t: str) -> float:
    h, m, s = t.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def ass_time(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def ass_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def write_ass(path: Path, sh: dict, title: str, caps, duration: float, cam_h: int, title_spans=None):
    font = sh.get("font", "Arial Black")
    ts, cs = sh.get("title_size", 74), sh.get("caption_size", 54)
    cap_margin = sh.get("caption_margin", 330)   # px from the bottom: just above TikTok/Reels text
    cap_color = sh.get("caption_color", "&H00FFFFFF")
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{font},{ts},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,6,3,5,70,70,0,1
Style: Cap,Arial,{cs},{cap_color},&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,2,2,90,90,{cap_margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if title:   # plain-text fallback, only used when the hook image couldn't be drawn
        for a, b in (title_spans if title_spans is not None else [(0, duration + 1)]):
            ev.append(f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Title,,0,0,0,,"
                      f"{{\\pos({W // 2},{cam_h})}}{ass_escape(title)}")
    for a, b, t in caps:
        ev.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Cap,,0,0,0,,{ass_escape(t)}")
    path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- layout ----
def game_crop(sh: dict) -> tuple[float, float, float, float]:
    """The part of the stream shown as gameplay, as shares of the frame: (left, top, width, height).

    game_zoom 1 = a full-height strip that exactly fills the gameplay box; above 1 zooms in,
    below 1 shows a wider area (fitted over a blur). game_x / game_y are where its centre sits
    (0 = left/top, 1 = right/bottom); game_x None = auto: centred, moved off the webcam."""
    cam_h = int(round(H * sh.get("cam_share", 0.38) / 2)) * 2
    gw = (W / (H - cam_h)) * 9 / 16                    # strip width as a share of a 16:9 frame
    z = max(0.1, float(sh.get("game_zoom", 1.0)))
    cw, ch = min(1.0, gw / z), min(1.0, 1.0 / z)
    if sh.get("game_x") is None:
        x, _, w, _ = sh["cam_box"]
        gx = 0.5 - cw / 2
        if x < gx + cw and x + w > gx:                 # cam sits in the strip: slide away from it
            gx = (x + w) if (x + w / 2) < 0.5 else (x - cw)
    else:
        gx = float(sh["game_x"]) - cw / 2
    gy = float(sh.get("game_y", 0.5)) - ch / 2
    return min(max(gx, 0.0), 1 - cw), min(max(gy, 0.0), 1 - ch), cw, ch


def layout_filter(sh: dict, ass_name: str, hook_png: bool = False) -> tuple[str, int]:
    """filter_complex graph: input 0 = clip, input 1 = hook PNG (optional). Output [out]."""
    g, y0 = layout_base(sh)
    if hook_png:   # 1080x600 hook image, centred on y0
        g += f"[st][1:v]overlay=0:{y0 - 300}:format=auto[st2];[st2]ass={ass_name}[out]"
    else:
        g += f"[st]ass={ass_name}[out]"
    return g, y0


def fit_filter(src: str, out: str, mode: str = "fit", tag: str = "f") -> str:
    """Any picture -> 1080x1920. fit: all of it, over a blurred copy of itself; fill: cropped to fill."""
    if mode == "fill":
        return (f"{src}scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
                f"setsar=1{out}")
    return (f"{src}split[{tag}a][{tag}b];[{tag}a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"boxblur=30:2,eq=brightness=-0.1[{tag}bg];[{tag}b]scale={W}:{H}:force_original_aspect_ratio=decrease"
            f":flags=lanczos[{tag}fg];[{tag}bg][{tag}fg]overlay=(W-w)/2:(H-h)/2,setsar=1{out}")


def layout_base(sh: dict) -> tuple[str, int]:
    """The clip ([0:v]) laid out as a 1080x1920 short, ending in [st]; + the hook's default height."""
    hook_y = sh.get("hook_y")                          # px from the top for the hook's centre
    if sh.get("layout") == "full":
        # whole frame, fitted inside 1080x1920 over a blurred copy (for clips that are already vertical)
        return fit_filter("[0:v]", "[st];", "fit", "L"), int(hook_y if hook_y is not None else H * 0.2)
    x, y, w, h = sh["cam_box"]
    cam_h = int(round(H * sh.get("cam_share", 0.38) / 2)) * 2
    game_h = H - cam_h
    ar_c, ar_g = W / cam_h, W / game_h
    fx, fy = sh.get("cam_focus_x", 0.5), sh.get("cam_focus_y", 0.3)
    cut = f"crop=iw*{w}:ih*{h}:iw*{x}:ih*{y}"
    cam_ar = (w * 16) / (h * 9)                       # webcam shape on a 16:9 stream
    if cam_ar >= ar_c * 0.85:
        # wide webcam: fill the whole top, trimming a little off the sides
        cam = (f"{cut},crop='min(iw,ih*{ar_c:.4f})':'min(ih,iw/{ar_c:.4f})':"
               f"'(iw-min(iw,ih*{ar_c:.4f}))*{fx}':'(ih-min(ih,iw/{ar_c:.4f}))*{fy}',"
               f"scale={W}:{cam_h}:flags=lanczos,setsar=1")
    else:
        # square-ish webcam: show all of it (no cut-off faces) over a blurred copy of itself
        cam = (f"{cut},split[c1][c2];[c1]scale={W}:{cam_h},boxblur=24:2,eq=brightness=-0.08[bg];"
               f"[c2]scale=-2:{cam_h}:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:0,setsar=1")
    gx, gy, cw, ch = game_crop(sh)
    crop = f"crop=iw*{cw:.4f}:ih*{ch:.4f}:iw*{gx:.4f}:ih*{gy:.4f}"
    if sh.get("game_zoom", 1.0) < 1.0:
        # zoomed out: the wider area fitted inside the gameplay box, over a blurred copy of it
        game = (f"{crop},split[g1][g2];[g1]scale={W}:{game_h}:force_original_aspect_ratio=increase,"
                f"crop={W}:{game_h},boxblur=24:2,eq=brightness=-0.1[gbg];"
                f"[g2]scale={W}:{game_h}:force_original_aspect_ratio=decrease:flags=lanczos[gfg];"
                f"[gbg][gfg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    else:
        game = f"{crop},scale={W}:{game_h}:flags=lanczos,setsar=1"
    g = f"[0:v]split[a][b];[a]{cam}[cam];[b]{game}[game];[cam][game]vstack[st];"
    return g, int(hook_y if hook_y is not None else cam_h)  # default: centred on the join


def has_audio_stream(ffmpeg: str, src: Path) -> bool:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(src)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return " Audio:" in r.stderr


def audio_mix(overlays, first_input: int, clip_start: float, total: float, orig_volume: float,
              src_has_audio: bool, base: str = "[0:a]"):
    """ffmpeg inputs + filter for the clip's own sound mixed with audio overlays.

    overlays: dicts with path, start (clip time where it begins), in (seconds into the audio
    file), dur (seconds of it to play), volume (1 = as is), fade_in, fade_out (seconds).
    Returns (extra input args, filter text ending in [aout]) or None when nothing needs mixing."""
    inputs, parts, labels = [], [], []
    if src_has_audio:
        parts.append(f"{base}volume={orig_volume:.3f},aformat=sample_rates=48000:channel_layouts=stereo[mix0]")
        labels.append("[mix0]")
    for ov in overlays or []:
        s0 = float(ov["start"]) - clip_start          # where it starts in the finished short
        a_in, length = float(ov.get("in", 0)), float(ov["dur"])
        cut = max(0.0, -s0)                          # it starts before the cut: skip that part of it
        s, a_in, length = s0 + cut, a_in + cut, length - cut
        length = min(length, total - s)
        if length <= 0.05:
            continue
        k = first_input + len(inputs) // 2
        inputs += ["-i", str(ov["path"])]
        f = (f"[{k}:a]atrim=start={a_in:.3f}:duration={length:.3f},asetpts=PTS-STARTPTS,"
             f"aformat=sample_rates=48000:channel_layouts=stereo,volume={float(ov.get('volume', 1)):.3f}")
        fi = max(0.0, float(ov.get("fade_in", 0)) - cut)
        if fi > 0:
            f += f",afade=t=in:st=0:d={min(fi, length):.3f}"
        fo = float(ov.get("fade_out", 0))
        if fo > 0 and s0 + float(ov["dur"]) <= total + 0.01:    # fade out only if it ends inside the short
            f += f",afade=t=out:st={max(0.0, length - fo):.3f}:d={min(fo, length):.3f}"
        if s > 0:
            f += f",adelay={int(round(s * 1000))}:all=1"
        lab = f"[mix{len(labels)}]"
        parts.append(f + lab)
        labels.append(lab)
    if not inputs and abs(orig_volume - 1) < 1e-3:
        return None                                  # just the clip's own sound, untouched
    if not labels:
        return None
    parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0[aout]")
    return inputs, ";".join(parts)


def render_short(ffmpeg: str, src: Path, out: Path, sh: dict, hook: str, emoji: str, caps,
                 duration: float, preview_at: float | None = None, timeout: int = 1800,
                 clip_seconds: float | None = None, trim: tuple[float, float] | None = None,
                 progress=None, overlays=None, orig_volume: float = 1.0) -> tuple[bool, str]:
    """Draw one short. With preview_at set, writes a single PNG frame at that time instead
    of the whole video (fast, for the editor). With preview_at AND clip_seconds, writes a
    quick half-size MP4 of that many seconds from there instead (a playable preview).
    trim=(start, end) keeps only that part of the clip (seconds) in the full video.
    overlays / orig_volume: extra audio mixed over the clip's own sound (see audio_mix).
    progress(fraction) is called as ffmpeg works. Returns (ok, ffmpeg error text)."""
    work = out.parent
    work.mkdir(parents=True, exist_ok=True)
    tag = f"_tmp_{os.getpid()}_{zlib.crc32(str(out).encode())}"
    ass, png = work / f"{tag}.ass", work / f"{tag}_hook.png"
    has_png = bool(hook) and render_hook_png(hook, emoji, png, sh)
    graph, hook_y = layout_filter(sh, ass.name, has_png)
    if preview_at is not None:
        start, length = preview_at, clip_seconds
    elif trim:
        start, length = max(0.0, trim[0]), max(0.1, trim[1] - trim[0])
    else:
        start, length = 0.0, None
    if start:                       # captions in the ASS are timed from 0: shift them to the start
        caps = [(a - start, b - start, t) for a, b, t in caps if b > start]
    if length:
        caps = [(a, min(b, length), t) for a, b, t in caps if a < length]
    write_ass(ass, sh, "" if has_png else hook, caps, length or duration, hook_y)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if progress:
        cmd += ["-progress", "pipe:1", "-nostats"]
    if start or preview_at is not None:
        cmd += ["-ss", f"{start:.3f}"]
    if length:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-i", str(src.resolve())]
    if has_png:
        cmd += ["-i", png.name]
    if preview_at is not None and clip_seconds:   # draw full size (same look), then shrink to half
        graph = graph[:-len("[out]")] + f"[full];[full]scale={W // 2}:{H // 2}[out]"
    mix = None
    if preview_at is None and (overlays or abs(orig_volume - 1) > 1e-3):
        mix = audio_mix(overlays, 2 if has_png else 1, start, length or duration, orig_volume,
                        has_audio_stream(ffmpeg, src))
    audio_map = "0:a?"
    if mix:
        cmd += mix[0]
        graph += ";" + mix[1]
        audio_map = "[aout]"
    cmd += ["-filter_complex", graph, "-map", "[out]"]
    if mix:                         # the mix can run past the video: stop with it
        cmd += ["-t", f"{(length or duration):.3f}"]
    tmp = work / (tag + out.suffix)
    if preview_at is not None and clip_seconds:
        cmd += ["-map", "0:a?", "-c:v", "libx264", "-threads", str(sh.get("threads", 6)), "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p",
                "-r", "30", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", tmp.name]
    elif preview_at is not None:
        cmd += ["-frames:v", "1", tmp.name]
    else:
        # x264 starts ~1.5 threads per CPU core by default; on a 20-thread CPU with little free memory
        # that fails ("Generic error in an external library"). 6 is as fast and far lighter.
        cmd += ["-map", audio_map, "-c:v", "libx264", "-threads", str(sh.get("threads", 6)), "-preset", sh.get("preset", "veryfast"),
                "-crf", str(sh.get("crf", 18)), "-pix_fmt", "yuv420p", "-r", "60", "-c:a", "aac",
                "-b:a", "192k", "-movflags", "+faststart", tmp.name]
    flags = 0x4000 if os.name == "nt" else 0          # BELOW_NORMAL priority: recording comes first
    try:
        if progress:                # stream ffmpeg's progress lines ("out_time_us=...") as it works
            total = (length or duration) * 1e6
            p = subprocess.Popen(cmd, cwd=str(work), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace", creationflags=flags)
            for line in p.stdout:
                if line.startswith("out_time_us=") and line[12:].strip().isdigit():
                    progress(min(1.0, int(line[12:]) / max(1.0, total)))
            p.wait(timeout=timeout)
            code, err = p.returncode, p.stderr.read()
        else:
            r = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, creationflags=flags)
            code, err = r.returncode, r.stderr
        if code != 0:
            tmp.unlink(missing_ok=True)
            return False, err[-600:]
        os.replace(tmp, out)
        return True, ""
    finally:
        ass.unlink(missing_ok=True)
        png.unlink(missing_ok=True)


# -------------------------------------------------------------- timeline ----
def timeline_captions(caps, items) -> list[tuple[float, float, str]]:
    """Captions (timed on the original clip) moved to where they land in the finished short:
    each piece of the clip on the timeline brings along the captions spoken in it."""
    out, t0 = [], 0.0
    for it in items:
        if it["type"] == "main":
            a, b = it["in"], it["out"]
            for s, e, txt in caps:
                if e > a and s < b:
                    out.append((t0 + max(s, a) - a, t0 + min(e, b) - a, txt))
        t0 += it["dur"]
    return sorted(out)


def render_timeline(ffmpeg: str, src: Path, out: Path, sh: dict, hook: str, emoji: str, caps,
                    items: list[dict], progress=None, overlays=None, orig_volume: float = 1.0,
                    timeout: int = 3600, hook_spans=None) -> tuple[bool, str]:
    """Draw a short from a timeline: pieces of the clip (laid out as webcam + gameplay) with other
    videos and photos in between, one after the other.

    items, in order: {"type": "main", "in", "out"}              a piece of src (seconds)
                     {"type": "video", "path", "in", "out", "volume", "fit", "has_audio"}
                     {"type": "image", "path", "dur", "fit"}
                     {"type": "freeze", "of": "main", "at", "dur"}   one frame of src (laid out), held
                     {"type": "freeze", "of": "video", "path", "at", "dur", "fit"}   one frame of a video, held
                     {"type": "gap", "dur"}                      black and silent (an empty stretch of the track)
    each with "dur" = how long it lasts in the short. fit: "fit" (all of it, blurred behind) or "fill".
    The hook shows the whole time, or only during hook_spans ([(start, end), ...] in short time) when given;
    captions follow the clip pieces; overlays start in short time."""
    work = out.parent
    work.mkdir(parents=True, exist_ok=True)
    tag = f"_tmp_{os.getpid()}_{zlib.crc32(str(out).encode())}"
    ass, png = work / f"{tag}.ass", work / f"{tag}_hook.png"
    total = sum(it["dur"] for it in items)
    spans = None
    if hook_spans is not None:                 # only these parts of the short show the hook
        spans = [(max(0.0, float(a)), min(total, float(b))) for a, b in hook_spans]
        spans = [(a, b) for a, b in spans if b - a > 0.02]
        if not spans:
            hook = ""
    has_png = bool(hook) and render_hook_png(hook, emoji, png, sh)
    base, hook_y = layout_base(sh)
    write_ass(ass, sh, "" if has_png else hook, timeline_captions(caps, items), total, hook_y, spans)

    mains = [it for it in items if it["type"] == "main"]
    mfreeze = [it for it in items if it["type"] == "freeze" and it.get("of") == "main"]
    uses = mains + mfreeze                      # everything drawn from the clip in its layout
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if progress:
        cmd += ["-progress", "pipe:1", "-nostats"]
    inputs: list[list[str]] = []
    graph: list[str] = []
    main_audio = has_audio_stream(ffmpeg, src)
    lo = min([it["in"] for it in mains] + [it["at"] for it in mfreeze], default=0.0)
    if uses:                                    # input 0: just the part of the clip that's used
        hi = max([it["out"] for it in mains] + [it["at"] + 0.25 for it in mfreeze])
        inputs.append(["-ss", f"{lo:.3f}", "-t", f"{hi - lo:.3f}", "-i", str(src.resolve())])
    else:
        inputs.append(["-f", "lavfi", "-i", f"color=black:s={W}x{H}:d=0.1"])
    hook_idx = None
    if has_png:
        hook_idx = len(inputs); inputs.append(["-i", png.name])
    norm_v = f"fps=60,format=yuv420p,setsar=1"
    norm_a = "aformat=sample_rates=48000:channel_layouts=stereo"
    if uses:
        graph.append(base + f"[st]split={len(uses)}" + "".join(f"[ms{i}]" for i in range(len(uses))))
    if mains:
        if main_audio:
            graph.append(f"[0:a]asplit={len(mains)}" + "".join(f"[ma{i}]" for i in range(len(mains))))
    segs, mi, fi = [], 0, len(mains)
    hold = lambda d: f"trim=end_frame=1,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={d + 0.1:.3f}"
    for n, it in enumerate(items):
        d = it["dur"]
        if it["type"] == "main":
            a, b = it["in"] - lo, it["out"] - lo
            graph.append(f"[ms{mi}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS,{norm_v}[v{n}]")
            if main_audio:
                graph.append(f"[ma{mi}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                             f"volume={orig_volume:.3f},{norm_a}[a{n}]")
            else:
                graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{n}]")
            mi += 1
        elif it["type"] == "gap":                # an empty stretch: black, silent
            graph.append(f"color=c=black:s={W}x{H}:r=60:d={d:.3f},{norm_v}[v{n}]")
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{n}]")
        elif it["type"] == "freeze" and it.get("of") == "main":   # one frame of the clip, laid out, held
            a = max(0.0, it["at"] - lo)
            graph.append(f"[ms{fi}]trim=start={a:.3f},setpts=PTS-STARTPTS,{hold(d)},{norm_v},trim=duration={d:.3f}[v{n}]")
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{n}]")
            fi += 1
        elif it["type"] == "freeze":            # one frame of another video, held
            k = len(inputs)
            inputs.append(["-ss", f"{it['at']:.3f}", "-t", "0.5", "-i", str(Path(it["path"]).resolve())])
            graph.append(fit_filter(f"[{k}:v]{hold(d)},", f",{norm_v},trim=duration={d:.3f}[v{n}]", it.get("fit", "fit"), f"i{n}"))
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{n}]")
        elif it["type"] == "video":
            k = len(inputs)
            inputs.append(["-ss", f"{it['in']:.3f}", "-t", f"{d:.3f}", "-i", str(Path(it["path"]).resolve())])
            graph.append(fit_filter(f"[{k}:v]setpts=PTS-STARTPTS,", f",{norm_v}[v{n}]", it.get("fit", "fit"), f"i{n}"))
            if it.get("has_audio"):
                graph.append(f"[{k}:a]asetpts=PTS-STARTPTS,volume={float(it.get('volume', 1)):.3f},{norm_a},"
                             f"apad,atrim=duration={d:.3f}[a{n}]")
            else:
                graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{n}]")
        else:                                   # a photo, shown for d seconds
            k = len(inputs)
            inputs.append(["-loop", "1", "-framerate", "60", "-t", f"{d:.3f}", "-i", str(Path(it["path"]).resolve())])
            graph.append(fit_filter(f"[{k}:v]", f",{norm_v},trim=duration={d:.3f}[v{n}]", it.get("fit", "fit"), f"i{n}"))
            graph.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{n}]")
        segs.append(f"[v{n}][a{n}]")
    graph.append("".join(segs) + f"concat=n={len(items)}:v=1:a=1[vc][ac]")
    if hook_idx is not None:
        on = "" if spans is None else ":enable='" + "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in spans) + "'"
        graph.append(f"[vc][{hook_idx}:v]overlay=0:{hook_y - 300}:format=auto{on}[vh];[vh]ass={ass.name}[out]")
    else:
        graph.append(f"[vc]ass={ass.name}[out]")
    audio_map = "[ac]"
    mix = audio_mix(overlays, len(inputs), 0.0, total, 1.0, True, base="[ac]") if overlays else None
    for i in inputs:
        cmd += i
    if mix:
        cmd += mix[0]
        graph.append(mix[1])
        audio_map = "[aout]"
    cmd += ["-filter_complex", ";".join(graph), "-map", "[out]", "-map", audio_map, "-t", f"{total:.3f}",
            "-c:v", "libx264", "-threads", str(sh.get("threads", 6)), "-preset", sh.get("preset", "veryfast"),
            "-crf", str(sh.get("crf", 18)), "-pix_fmt", "yuv420p", "-r", "60", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart"]
    tmp = work / (tag + out.suffix)
    cmd.append(tmp.name)
    flags = 0x4000 if os.name == "nt" else 0          # BELOW_NORMAL priority
    try:
        if progress:
            p = subprocess.Popen(cmd, cwd=str(work), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace", creationflags=flags)
            err_lines: list[str] = []
            t = threading.Thread(target=lambda: err_lines.extend(p.stderr), daemon=True)   # don't let stderr fill up
            t.start()
            for line in p.stdout:
                if line.startswith("out_time_us=") and line[12:].strip().isdigit():
                    progress(min(1.0, int(line[12:]) / max(1.0, total * 1e6)))
            p.wait(timeout=timeout); t.join(5)
            code, err = p.returncode, "".join(err_lines)
        else:
            r = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, creationflags=flags)
            code, err = r.returncode, r.stderr
        if code != 0:
            tmp.unlink(missing_ok=True)
            return False, err[-800:]
        os.replace(tmp, out)
        return True, ""
    finally:
        ass.unlink(missing_ok=True)
        png.unlink(missing_ok=True)


# ------------------------------------------------------------------ make ----
def channel_configs():
    yield load_config(ROOT / "config.toml")
    for p in sorted((ROOT / "channels").glob("*/config.toml")):
        yield load_config(p)


def make_one(cfg, sh, m: dict, out_dir: Path, log) -> Path | None:
    cdir = cfg["paths"]["clips_dir"]
    src = cdir / m["files"]["clip"]
    if not src.exists():
        return None
    name = sh.get("title_name", sh.get("display_name", m["channel"]))
    caps = srt_events(cdir / m["files"].get("srt", m["name"] + ".srt"))
    full_title = context_title(m, name, caps, cfg["stream"]["stream_delay"])
    title = plain(full_title)                         # file name: no emoji
    used_chat = full_title.startswith(("Chat:", "Chat after this:")) or "had chat typing" in full_title
    hook = plain(hook_text(m, sh.get("hook_subject", "Bro"), used_chat))   # on-screen text
    out = out_dir / f"{safe_filename(title)}.mp4"
    if out.exists():                                  # same title twice: add the time
        when = time.strftime("%H%M", time.localtime(m["start_ms"] / 1000))
        out = out_dir / f"{safe_filename(title)} ({when}).mp4"
    ok, err = render_short(cfg["tools"]["ffmpeg"], src, out, sh, hook, hook_emoji(m), caps, m.get("duration", 60))
    if not ok:
        log.info("short failed for %s: %s", m["name"], err)
        return None
    # the post caption, ready to paste
    tags = sh.get("hashtags", "")
    mention = sh.get("mention", "")
    out.with_suffix(".txt").write_text(
        f"{full_title}\n\n{mention} {tags}".strip() + "\n\n"
        f"(stream: https://twitch.tv/{m['channel']} · {m.get('stream_date', '')})\n", encoding="utf-8")
    return out


def run_pass(only, limit, log) -> int:
    made = 0
    for cfg in channel_configs():
        sh = cfg.get("shorts", {})
        ch = cfg["stream"]["channel"]
        if not sh.get("enabled", True) or "cam_box" not in sh or (only and ch not in only):
            continue
        name = sh.get("display_name", ch)
        out_dir = OUT_ROOT / safe_filename(name)
        out_dir.mkdir(parents=True, exist_ok=True)
        done_f = out_dir / ".done.txt"
        done = set(done_f.read_text(encoding="utf-8").split()) if done_f.exists() else set()
        metas = []
        for f in cfg["paths"]["clips_dir"].glob("*.json"):       # top clips only, not maybe/
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if m.get("name") and m["name"] not in done and m.get("duration", 0) >= sh.get("min_seconds", 8):
                metas.append(m)
        metas.sort(key=lambda m: m["start_ms"], reverse=True)    # newest first
        for m in metas:
            if limit and made >= limit:
                return made
            t0 = time.time()
            out = make_one(cfg, sh, m, out_dir, log)
            with open(done_f, "a", encoding="utf-8") as f:     # also on failure: don't retry forever
                f.write(m["name"] + "\n")
            if out:
                made += 1
                log.info("SHORT READY %s (%.0fs)", out.relative_to(ROOT), time.time() - t0)
    return made


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--watch", action="store_true", help="keep checking for new clips every minute")
    ap.add_argument("--only", nargs="*", help="channel names (default: all)")
    ap.add_argument("--limit", type=int, default=0, help="stop after making this many")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if setup_logging is None:
        sys.exit("common.py / config.toml not found: the batch mode needs the clip-watcher pipeline. "
                 "For Google Drive clips run:  python app.py  (or double-click \"start editor.bat\")")
    log = setup_logging("shorts", load_config(ROOT / "config.toml"))
    only = {o.lower() for o in args.only} if args.only else None
    while True:
        n = run_pass(only, args.limit, log)
        if not args.watch:
            log.info("%d shorts made", n)
            return
        time.sleep(60)


if __name__ == "__main__":
    main()
