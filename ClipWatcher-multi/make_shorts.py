#!/usr/bin/env python3
"""make_shorts.py — turn finished clips into ready-to-post 1080x1920 shorts.

Layout (like the popular gaming clip pages):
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
import subprocess
import sys
import time
import zlib
from pathlib import Path

from common import ROOT, load_config, setup_logging, video_codec_args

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
                   r"|terroris|isis|horny|naked|nude|strip|penis|vagina|genital|nipple|testicle|balls\b|erection|boner|orgasm|masturbat|condom|"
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
DANGLING = {"was", "the", "a", "an", "to", "and", "of", "my", "i", "is", "are", "be", "for", "with", "that", "but", "or",
            "so", "if", "in", "on", "at", "this", "we", "you", "they", "he", "she", "it's", "oh", "uh", "um", "like",
            "your", "our", "their", "his", "her", "gonna", "just", "then", "because", "when", "what's",
            "these", "those", "some", "any", "there", "where", "who", "how", "very", "really", "about"}
FILLER = re.compile(r"\b(like|um+|uh+|you know)\b[, ]*", re.I)
CHAT_SKIP = re.compile(r"@|http|clip|discord|reach|money|\d{3,}|subscribe|follow|prime|giveaway|bot\b", re.I)

QUOTE_TPL = {
    "laugh": ['{N}: "{q}"', 'Bro said "{q}"', '"{q}" – {N}', 'When {N} said "{q}"', '{N} really said "{q}"',
              '"{q}" – {N} in {G}', '{N} out of nowhere: "{q}"', '"{q}" I\'m crying', 'Not {N} saying "{q}"',
              '{N} said "{q}" with a straight face'],
    "agitated": ['{N} lost it: "{q}"', '"{q}" – {N}', '{N} was NOT ready: "{q}"', '{N} crashing out: "{q}"',
                 '"{q}" – {N} after this', '{N} rage quit energy: "{q}"', '{G} broke {N}: "{q}"',
                 '"{q}" – {N}, completely cooked'],
    "wow": ['"{q}" – {N}', '{N} could not believe it: "{q}"', '{N}\'s reaction: "{q}"', '"{q}" – {N}, shook',
            'Even {N} said "{q}"'],
    "spicy": ['Ayo {N}: "{q}"', '"{q}" – {N}', '{N} said "{q}" and chat lost it', '"{q}" – {N} 👀',
              'Chat after {N} said "{q}"'],
    "hype": ['{N}: "{q}"', '"{q}" – {N}', '{N} went crazy: "{q}"', '"{q}" – {N} cooking'],
    "lw": ['{N}: "{q}"', '"{q}" – {N}', '"{q}" – {N}, W or L?', '{N}: "{q}" Massive W'],
    "emote": ['{N}: "{q}"', '"{q}" – {N}', '{N} said "{q}" and chat broke'],
    "cam": ['{N}: "{q}"', '"{q}" – {N}', '{N} on cam: "{q}"', '"{q}" – {N}, watch the cam'],
    "loud": ['{N} screaming "{q}"', '"{q}" – {N}', '{N} yelled "{q}"', '"{q}!!" – {N}, volume warning'],
}
CHAT_TPL = ['Chat after this: "{c}"', 'Chat: "{c}"', '{N} had chat typing "{c}"', 'Chat instantly: "{c}"',
            'Chat would NOT stop typing "{c}"', 'Every chatter: "{c}"', 'Chat\'s only response: "{c}"',
            '{N}\'s chat: "{c}"', 'Chat went "{c}" and they\'re right']
GAME_TPL = {   # {G} = the channel's [shorts] game; lines with {G} are skipped when it isn't set
    "laugh": ["{N} in {G} is a different breed", "{N} vs {G} is too funny", "{N} really did that in {G}",
              "{N} is not built for {G}", "{G} with {N} is pure comedy", "Chat could NOT breathe after this"],
    "agitated": ["{G} had {N} going crazy", "{N} was NOT ready for {G}", "Nothing goes right for {N} in {G}",
                 "This is why {N} can't have nice things", "{N} vs {G}: {G} won"],
    "wow": ["{N} found something crazy in {G}", "{N} actually pulled this off in {G}", "{N} did the impossible in {G}",
            "{G} had no answer for {N}", "{N}'s aura in {G} is unreal", "Nobody expected this from {N}",
            "{N} just broke {G}"],
    "spicy": ["Ayo {N}", "{N} had chat down bad", "{N} broke chat", "Chat was NOT ready for {N}",
              "{N} had chat acting up", "Chat couldn't handle {N}", "{N} and chat went crazy",
              "This {N} moment had chat in shambles"],
    "lw": ["W or L {N}?", "Chat's verdict on {N} was instant", "{N} took the biggest W", "Massive {N} W",
           "Chat crowned {N}", "{N} W or nah?"],
    "hype": ["{N} cooked in {G}", "{N}'s best {G} moment", "{N} was built for {G}", "Peak {N} in {G}",
             "{N} went full main character", "{N} is aura farming in {G}", "{N} cooked and served"],
    "emote": ["Chat went full emote mode for {N}", "{N} broke chat", "Chat flooded for {N}",
              "{N} had chat spamming", "Chat had zero chill for {N}"],
    "cam": ["Wait for it… {N}", "{N} on cam", "Watch {N}'s face", "{N}'s reaction is everything",
            "Keep your eyes on {N}", "{N} on stream like this"],
    "loud": ["{N} could NOT hold it in", "{N} lost it here", "{N} screamed the house down", "Volume warning: {N}",
             "{N} scream of the year"],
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
        # whisper fragments ("I changing oh", "oh no, I was"): skip lines that stop mid-sentence
        last = words[-1].lower().strip(",.!?")
        if last in DANGLING or sum(len(w.strip(",.!?")) >= 3 for w in words) < 2:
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
    "laugh": ["😭😭", "💀💀", "😂🤣", "😭💀", "🤣🤣", "😹😹", "💀😭", "🥀🥀", "😂😂"],
    "agitated": ["😭😭", "😳😳", "💀", "😭", "🤬🤬", "😤😤", "🥀", "😵‍💫", "🫠🫠"],
    "wow": ["😳🤯", "🤯🤯", "😱", "😮😮", "🫢🫢", "‼️‼️", "👁️👄👁️"],
    "spicy": ["👀🥵", "🥵🥵", "👀👀", "😳👀", "🫣🫣", "🙈🙈", "😏😏", "🔥👀", "🫦"],
    "lw": ["🏆🔥", "💯💯", "🔥🔥", "🐐🐐", "👑👑", "🏆🏆"],
    "emote": ["💀💀", "😭😭", "🗣️🔥", "🤯🤯"],
    "cam": ["👀👀", "👀", "🫣", "📸👀", "😳😳"],
    "loud": ["😭🔊", "😱😱", "🔊🔊", "🗣️🗣️", "📢📢"],
    "hype": ["🔥🔥", "🐐🔥", "🐐🐐", "🎬🔥", "👑🔥", "💯🔥"],
}


def hook_emoji(m: dict) -> str:
    opts = HOOK_EMOJI.get(m.get("dominant"), HOOK_EMOJI["hype"])
    return opts[zlib.crc32((m["name"] + "emoji").encode()) % len(opts)]


EDGE = next((p for p in (Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
                         Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe")
             if p.exists()), None)


def render_hook_png(text: str, emoji: str, out_png: Path, sh: dict) -> bool:
    """TikTok-style hook: bold black capitals on white rounded highlight boxes, with
    colour emoji. Drawn by Microsoft Edge (headless) because ffmpeg can't draw colour
    emoji. 1080x600 transparent PNG with the text centred. False if Edge isn't there."""
    if not EDGE:
        return False
    import html as _html
    t = _html.escape(text)
    game = _html.escape(sh.get("game", ""))
    if " " in game:                                    # keep "GTA 6" / "Rocket League" on one line
        t = t.replace(game, game.replace(" ", "&nbsp;"))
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
    page_f = out_png.with_suffix(".html")
    page_f.write_text(page, encoding="utf-8")
    prof = Path(os.environ.get("TEMP", str(OUT_ROOT))) / "clipwatch_edge"
    try:
        subprocess.run([str(EDGE), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        f"--user-data-dir={prof}", "--default-background-color=00000000",
                        f"--window-size={W},600", f"--screenshot={out_png}", page_f.resolve().as_uri()],
                       capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        page_f.unlink(missing_ok=True)
    return out_png.exists() and out_png.stat().st_size > 0


HOOK_TPL = {   # on-screen hook over the join, narrator style ("Bro found the first {G} glitch")
    "laugh": ["{S} can't be serious", "{S} really said that", "I can't breathe", "{S} is a different breed",
              "{S} is NOT built for {G}", "This one got me", "{S} is actually unhinged", "Why is this so funny",
              "Chat is in shambles", "{S} is diabolical for this", "I'm crying real tears", "Not the ending",
              "{S} woke up and chose chaos", "This is comedy gold", "{S} needs to be studied",
              "The timing on this", "Bro I'm weak", "This is peak content"],
    "agitated": ["{S} was NOT ready", "This went wrong so fast", "{S} is losing it", "Wait for it…",
                 "{G} is not fair", "{S} is crashing out", "Everything went wrong", "{S} is NOT okay",
                 "This escalated quickly", "{G} is personal now", "{S} is cooked", "Watch it all fall apart",
                 "That was a crime", "Pure chaos", "{S} is possessed right now", "Rage mode activated"],
    "wow": ["No way this just happened", "{S} actually pulled this off", "{S} found something crazy in {G}",
            "Wait… what?", "Did that just happen?", "{S}'s aura is insane", "Nobody saw this coming",
            "This shouldn't be possible", "{G} is wild", "{S} is built different", "Rewind that",
            "The disrespect", "{S} just made history"],
    "spicy": ["Ayo…", "Chat was NOT ready for this", "Why is chat like this", "Ayo, wait…",
              "Chat forgot how to type", "Chat needs to go outside", "Chat is down horrendous",
              "This got spicy real quick", "Not chat losing it", "Chat went silent… then this",
              "Ayo chat calm down", "Chat started acting up", "{S} knew exactly what {S2} was doing",
              "The way chat reacted", "Somebody hold chat back"],
    "lw": ["Chat had to decide: W or L?", "Chat said W", "Massive W or huge L?", "Biggest W of the stream",
           "Chat spammed W for this", "Certified W moment", "W or L? Be honest", "Chat was split on this",
           "Instant W", "Chat voted and it's a W"],
    "emote": ["Chat went crazy for this", "Chat broke", "The emote wall says it all", "Chat lost it completely",
              "Chat flooded instantly", "Chat had no words", "Chat combusted", "The chat reaction says it all"],
    "cam": ["Wait for it…", "Watch till the end", "Chat was NOT ready for this", "Look at the cam",
            "The cam saw everything", "Keep your eyes on the cam", "Not on camera", "Watch closely",
            "The way {S} reacted", "Cam reaction says it all", "This was on stream btw"],
    "loud": ["{S} could NOT hold it in", "Volume warning", "{S} lost it", "Headphone users beware",
             "Turn your volume down", "{S} screamed so loud", "Protect your ears", "That scream though",
             "{S} woke up the whole house", "The neighbours heard this"],
    "hype": ["{S} cooked here", "This is peak {G}", "{S} is {OBJ}", "{S} is different", "Clip of the year",
             "This is cinema", "{S} cooked {G}", "Absolute cinema", "Peak gaming right here",
             "Aura farming in {G}", "{S} went crazy", "Hall of fame clip"],
}


CAPTION_HOOK_TPL = {   # on-screen hook built from what the streamer SAID at the peak ({q})
    "laugh": ['{S} really said "{q}"', 'Not {OBJ} saying "{q}"', '"{q}" BRO WHAT', 'When {S2} said "{q}"',
              '"{q}" I\'m crying', '{S} said "{q}" with a straight face', '"{q}" is crazy work'],
    "agitated": ['{S} crashing out: "{q}"', '"{q}" {S2} is DONE', '{S} lost it: "{q}"', '"{q}" it\'s over',
                 '{S} after this: "{q}"', '"{q}" pure chaos'],
    "wow": ['"{q}" no way', '{S} could NOT believe it: "{q}"', '"{q}" wait WHAT', '{S}: "{q}" (shook)'],
    "spicy": ['Ayo "{q}"', '"{q}" chat was NOT ready', '{S} really said "{q}" on stream', '"{q}" ayo??',
              '{S} said "{q}" and chat went feral', '"{q}" excuse me??'],
    "lw": ['"{q}" massive W', '{S}: "{q}" W or L?', '"{q}" W behaviour'],
    "emote": ['"{q}" and chat broke', '{S} said "{q}" chat went crazy'],
    "cam": ['"{q}" watch {OBJ}', '{S} on cam: "{q}"', '"{q}" look at {OBJ}', 'Watch {OBJ} say "{q}"'],
    "loud": ['{S} was screaming "{q}"', '"{q}!!" volume warning', '{S} yelled "{q}"', '"{q}!!" the neighbours heard'],
    "hype": ['"{q}" {S2} cooked', '{S}: "{q}" peak content', '"{q}" absolute cinema'],
}


def caption_hook(m: dict, caps, subject: str, delay: float) -> str | None:
    """On-screen hook made from the streamer's own punchiest line near the peak.
    None when they didn't say anything usable (then the usual hooks are used)."""
    start = (m.get("video_ranges") or [[m["start_ms"] / 1000 - delay]])[0][0]
    peak_t = m.get("peak_ms", m["start_ms"]) / 1000 - delay - start
    q = best_streamer_line(caps, peak_t)
    if not q:
        return None
    words = q.rstrip(".!?,").split()
    if len(words) > 7:                                 # keep the hook short and readable
        q = " ".join(words[:7]) + "…"
    else:
        q = " ".join(words) + ("?" if q.endswith("?") else "")
    dom = m.get("dominant", "hype")
    tpl = CAPTION_HOOK_TPL.get(dom, CAPTION_HOOK_TPL["hype"])
    she = subject.lower() in ("she", "her", "girl", "queen")
    pick = tpl[zlib.crc32((m["name"] + "caphook").encode()) % len(tpl)]
    return pick.format(q=q, S=subject, S2="she" if she else "he", OBJ="her" if she else "him")


def pick(opts: list[str], h: int, game: str) -> str:
    """One template, chosen by hash. Lines that name the game ({G}) are only used when the
    channel's [shorts] game is set; with a game set the full list is used (same picks as ever)."""
    usable = opts if game else [o for o in opts if "{G}" not in o]
    usable = usable or opts
    return usable[h % len(usable)]


def hook_text(m: dict, subject: str, title_used_chat: bool, game: str = "") -> str:
    """Short on-screen hook. A phrase chat SHOUTED makes the best hook; otherwise a
    narrator line for the reaction type. Always different from the file/post title."""
    if not title_used_chat:
        c = best_chat_line(m)
        if c and sum(ch.isupper() for ch in c) > 0.6 * max(1, sum(ch.isalpha() for ch in c)):
            return c
    dom = m.get("dominant", "hype")
    tpl = HOOK_TPL.get(dom, HOOK_TPL["hype"])
    h = zlib.crc32((m["name"] + "hook").encode())
    she = subject.lower() in ("she", "her", "girl", "queen")
    return pick(tpl, h, game).format(S=subject, S2="she" if she else "he", OBJ="HER" if she else "HIM",
                                     G=game or "the game")


def context_title(m: dict, name: str, caps, delay: float, game: str = "") -> str:
    """Catchy title built from what happened: the streamer's line near the peak,
    else a phrase chat spammed, else a line for the reaction type (naming the game if set)."""
    dom = m.get("dominant", "hype")
    h = zlib.crc32(m["name"].encode())
    start = (m.get("video_ranges") or [[m["start_ms"] / 1000 - delay]])[0][0]
    peak_t = m.get("peak_ms", m["start_ms"]) / 1000 - delay - start
    q = best_streamer_line(caps, peak_t)
    g = game or "the game"
    if q:
        tpl = QUOTE_TPL.get(dom, QUOTE_TPL["hype"])
        title = pick(tpl, h, game).format(N=name, q=q, G=g)
    elif (c := best_chat_line(m)):
        title = CHAT_TPL[h % len(CHAT_TPL)].format(N=name, c=c)
    else:
        tpl = GAME_TPL.get(dom, GAME_TPL["hype"])
        title = pick(tpl, h, game).format(N=name, G=g)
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


def write_ass(path: Path, sh: dict, title: str, caps, duration: float, cam_h: int):
    font = sh.get("font", "Arial Black")
    ts, cs = sh.get("title_size", 74), sh.get("caption_size", 54)
    cap_margin = sh.get("caption_margin", 330)   # px from the bottom: just above TikTok/Reels text
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{font},{ts},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,6,3,5,70,70,0,1
Style: Cap,Arial,{cs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,2,2,90,90,{cap_margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if title:   # plain-text fallback, only used when the hook image couldn't be drawn
        ev.append(f"Dialogue: 1,{ass_time(0)},{ass_time(duration + 1)},Title,,0,0,0,,"
                  f"{{\\pos({W // 2},{cam_h})}}{ass_escape(title)}")
    for a, b, t in caps:
        ev.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Cap,,0,0,0,,{ass_escape(t)}")
    path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- layout ----
def cam_chain(box, cam_h: int, fx=0.5, fy=0.3, tag="") -> str:
    """Filter chain turning the stream frame into the W x cam_h webcam strip for `box`."""
    x, y, w, h = box
    ar_c = W / cam_h
    cut = f"crop=iw*{w}:ih*{h}:iw*{x}:ih*{y}"
    if (w * 16) / (h * 9) >= ar_c * 0.85:
        # wide webcam: fill the whole top, trimming a little off the sides
        return (f"{cut},crop='min(iw,ih*{ar_c:.4f})':'min(ih,iw/{ar_c:.4f})':"
                f"'(iw-min(iw,ih*{ar_c:.4f}))*{fx}':'(ih-min(ih,iw/{ar_c:.4f}))*{fy}',"
                f"scale={W}:{cam_h}:flags=lanczos,setsar=1")
    # square-ish webcam: show all of it (no cut-off faces) over a blurred copy of itself
    return (f"{cut},split[c1{tag}][c2{tag}];[c1{tag}]scale={W}:{cam_h},boxblur=24:2,eq=brightness=-0.08[bg{tag}];"
            f"[c2{tag}]scale=-2:{cam_h}:flags=lanczos[fg{tag}];[bg{tag}][fg{tag}]overlay=(W-w)/2:0,setsar=1")


def layout_filter(sh: dict, ass_name: str, hook_png: bool = False, track=None) -> tuple[str, int]:
    """filter_complex graph: input 0 = clip, input 1 = hook PNG (optional). Output [out].
    track (from facetrack.track): None = fixed cam_box; {"mode": "split", "sections": ...}
    = a different webcam crop per time section; {"mode": "full", "cx": ...} = no split,
    a 9:16 crop of the whole frame centred on the streamer (IRL / camera clips)."""
    x, y, w, h = sh["cam_box"]
    cam_h = int(round(H * sh.get("cam_share", 0.38) / 2)) * 2
    game_h = H - cam_h
    fx, fy = sh.get("cam_focus_x", 0.5), sh.get("cam_focus_y", 0.3)
    if track and track.get("mode") == "full":
        cx = track.get("cx", 0.5)
        g = (f"[0:v]crop=ih*9/16:ih:'min(max(iw*{cx}-ih*9/32,0),iw-ih*9/16)':0,"
             f"scale={W}:{H}:flags=lanczos,setsar=1[st];")
    else:
        sections = (track or {}).get("sections") or [(0.0, None, (x, y, w, h))]
        if len(sections) == 1:
            cam = f"[a]{cam_chain(sections[0][2], cam_h, fx, fy)}[cam];"
        else:
            # one crop per stretch of time: every crop runs all the time and each is shown
            # only during its own stretch (overlay enable=...). Unlike trim+concat this
            # never buffers frames, so it can't stall on a busy PC.
            k = len(sections)
            cam = f"[a]split={k}" + "".join(f"[s{i}]" for i in range(k)) + ";"
            for i, (a, b, box) in enumerate(sections):
                cam += f"[s{i}]{cam_chain(box, cam_h, fx, fy, tag=str(i))}[c{i}];"
            last = "c0"
            for i, (a, b, box) in enumerate(sections[1:], start=1):
                when = f"gte(t,{a})" if b is None else f"between(t,{a},{b})"
                out_lbl = "cam" if i == k - 1 else f"m{i}"
                cam += f"[{last}][c{i}]overlay=0:0:enable='{when}'[{out_lbl}];"
                last = out_lbl
        # gameplay: a full-height slice of shape W:game_h, centred on the screen but
        # pushed out of the way of the (usual) webcam if they overlap
        gw = (W / game_h) * 9 / 16                     # slice width as a share of a 16:9 frame
        gx = 0.5 - gw / 2
        if x < gx + gw and x + w > gx:                 # cam sits in the slice: slide away from it
            gx = (x + w) if (x + w / 2) < 0.5 else (x - gw)
        gx = min(max(gx, 0.0), 1 - gw)
        game = f"crop=iw*{gw:.4f}:ih:iw*{gx:.4f}:0,scale={W}:{game_h}:flags=lanczos,setsar=1"
        g = f"[0:v]split[a][b];{cam}[b]{game}[game];[cam][game]vstack[st];"
    if hook_png:   # 1080x600 hook image, centred on the join between webcam and gameplay
        # hook_offset > 0 moves the hook down into the gameplay so it never covers the streamer
        g += (f"[st][1:v]overlay=0:{cam_h - 300 + int(sh.get('hook_offset', 0))}:format=auto[st2];"
              f"[st2]ass={ass_name}[out]")
    else:
        g += f"[st]ass={ass_name}[out]"
    return g, cam_h


_refs: dict = {}


def follow_streamer(cfg, sh, src: Path, out_dir: Path, log):
    """facetrack result for this clip, or None (fixed cam_box) if switched off, OpenCV is
    missing, or anything goes wrong. The streamer's room profile is cached per streamer."""
    if not sh.get("follow_face", True):
        return None
    try:
        import facetrack
        if not facetrack.AVAILABLE:
            return None
        key = str(out_dir)
        if key not in _refs:
            clips = [p for p in cfg["paths"]["clips_dir"].glob("*.mp4")
                     if not p.stem.endswith(("_captioned", "_vertical"))]
            _refs[key] = facetrack.reference(sh["cam_box"], clips, out_dir / ".room_ref.json")
        cam_h = int(round(H * sh.get("cam_share", 0.38) / 2)) * 2
        return facetrack.track(src, sh["cam_box"], W / cam_h, _refs[key], log)
    except Exception as e:                        # never let tracking break a short
        log.info("streamer tracking skipped for %s: %s", src.name, e)
        return None


# ------------------------------------------------------------------ make ----
def channel_configs():
    yield load_config(ROOT / "config.toml")
    for p in sorted((ROOT / "channels").glob("*/config.toml")):
        # [stream] enabled = false only stops RECORDING; shorts are still made from existing
        # clips unless [shorts] enabled = false
        yield load_config(p)


def make_one(cfg, sh, m: dict, out_dir: Path, log) -> Path | None:
    cdir = cfg["paths"]["clips_dir"]
    src = cdir / m["files"]["clip"]
    if not src.exists():
        return None
    name = sh.get("title_name", sh.get("display_name", m["channel"]))
    srt_path = cdir / m["files"].get("srt", m["name"] + ".srt")
    if (cfg["clip"].get("captions_streamer_only", True) and srt_path.exists()
            and not srt_path.with_suffix(".full.srt").exists()):
        # older clip: remove the game characters' lines once (cutter does this for new clips)
        from voicefilter import filter_srt
        try:
            filter_srt(cfg["tools"]["ffmpeg"], src, srt_path, strip=cfg["clip"].get("game_subtitle_box"))
        except (OSError, subprocess.SubprocessError) as e:
            log.info("in-game dialogue filter skipped for %s: %s", m["name"], e)
    caps = srt_events(srt_path)
    delay = cfg["stream"]["stream_delay"]
    subject = sh.get("hook_subject", "Bro")
    ai = None
    if sh.get("ai_hooks", True):
        import ai_hooks
        ai = ai_hooks.write(m, caps, name, subject, delay, out_dir / ".ai_hooks.json", BLOCK, log,
                            game=sh.get("game", ""))
    cap_hook = None if ai else (caption_hook(m, caps, subject, delay) if sh.get("hook_from_caption", True) else None)
    if ai:
        # Claude read the transcript + chat and wrote both (emoji kept in the title for the post text)
        hook, full_title = plain(ai[0]), ai[1]
    elif cap_hook:
        # the streamer's line goes in the middle; the title then uses chat / a reaction line instead
        hook = plain(cap_hook)
        full_title = context_title(m, name, [], delay, sh.get("game", ""))
    else:
        full_title = context_title(m, name, caps, delay, sh.get("game", ""))
        used_chat = full_title.startswith(("Chat", "Every chatter")) or "had chat typing" in full_title
        hook = plain(hook_text(m, subject, used_chat, sh.get("game", "")))   # on-screen text
    title = plain(full_title)                         # file name: no emoji
    out = out_dir / f"{safe_filename(title)}.mp4"
    if out.exists():                                  # same title twice: add the time
        when = time.strftime("%H%M", time.localtime(m["start_ms"] / 1000))
        out = out_dir / f"{safe_filename(title)} ({when}).mp4"
    ass = out_dir / f"_tmp_{m['name']}.ass"
    png = out_dir / f"_tmp_{m['name']}.png"
    has_png = render_hook_png(hook, hook_emoji(m), png, sh)
    track = follow_streamer(cfg, sh, src, out_dir, log)   # keep the streamer in view if the layout changes
    graph, cam_h = layout_filter(sh, ass.name, has_png, track)
    write_ass(ass, sh, "" if has_png else hook, caps, m.get("duration", 60), cam_h)
    tmp = out.with_name("_tmp_" + m["name"] + ".mp4")
    cmd = [cfg["tools"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
    if has_png:
        cmd += ["-i", png.name]
    cmd += ["-filter_complex", graph, "-map", "[out]", "-map", "0:a?", *video_codec_args(cfg, crf=sh.get("crf", 18), preset=sh.get("preset", "veryfast")),
           "-pix_fmt", "yuv420p", "-r", "60", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", tmp.name]
    flags = 0x4000 if os.name == "nt" else 0          # BELOW_NORMAL priority: recording comes first
    try:
        r = subprocess.run(cmd, cwd=str(out_dir), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=1800, creationflags=flags)
        if r.returncode != 0:
            log.info("short failed for %s: %s", m["name"], r.stderr[-400:])
            tmp.unlink(missing_ok=True)
            return None
        os.replace(tmp, out)
    finally:
        ass.unlink(missing_ok=True)
        png.unlink(missing_ok=True)
    # the short as an editor project, so it can be opened and changed in the Shorts studio
    try:
        write_project(out, src, srt_path, m, sh, hook, hook_emoji(m), full_title, name, track, cam_h)
    except (OSError, TypeError, ValueError) as e:
        log.info("editor project not saved for %s: %s", m["name"], e)
    # the post caption, ready to paste
    tags = sh.get("hashtags", "")
    mention = sh.get("mention", "")
    out.with_suffix(".txt").write_text(
        f"{full_title}\n\n{mention} {tags}".strip() + "\n\n"
        f"(stream: {m.get('channel_url') or 'https://twitch.tv/' + m['channel']} · {m.get('stream_date', '')})\n",
        encoding="utf-8")
    return out


def write_project(out: Path, src: Path, srt_path: Path, m: dict, sh: dict, hook: str, emoji: str,
                  full_title: str, name: str, track, cam_h: int):
    """<short>.project.json: every choice behind this short, in the editor's own settings format
    (the Shorts studio opens it, so the hook, title, layout and captions stay editable)."""
    cam, layout = list(sh["cam_box"]), "split"
    if track and track.get("mode") == "full":
        layout = "full"
    elif track and track.get("sections"):
        cam = list(track["sections"][0][2])          # the editor uses one webcam box: the first one
    dur = float(m.get("duration") or 60)
    settings = {
        "layout": layout, "cam": [round(float(v), 4) for v in cam], "cam_share": sh.get("cam_share", 0.38),
        "cam_detected": True,
        "hook": hook, "emoji": emoji, "hook_size": sh.get("hook_size", 66),
        "hook_y": cam_h + int(sh.get("hook_offset", 0)),
        "caption_size": sh.get("caption_size", 54), "caption_margin": sh.get("caption_margin", 330),
        "title": full_title, "hashtags": sh.get("hashtags", ""), "mention": sh.get("mention", ""),
        "name": name, "auto_text": False,
        "timeline": [{"id": "m1", "type": "main", "in": 0.0, "out": round(dur, 3)}],
    }
    proj = {"version": 1, "clip": m["name"], "clip_file": src.name,
            "srt": srt_path.name if srt_path.exists() else None, "channel": m.get("channel", ""),
            "made": int(time.time()), "follows_streamer": bool(track), "settings": settings}
    tmp = out.with_name("_tmp_" + out.stem + ".project.json")
    tmp.write_text(json.dumps(proj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, out.with_suffix(".project.json"))


def sync_copies(sh: dict, out_dir: Path, log):
    """Copy finished shorts (+ caption .txt) to [shorts] copy_to/<Streamer>/, e.g. a
    Google Drive for desktop folder. Each file is copied once (.copied.txt), so deleting
    it from Drive after posting won't bring it back."""
    dest_root = sh.get("copy_to", "").strip()
    if not dest_root:
        return
    import shutil
    dest = Path(dest_root) / out_dir.name
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.info("copy_to not reachable (%s): %s", dest, e)
        return
    rec = out_dir / ".copied.txt"
    copied = set(rec.read_text(encoding="utf-8").splitlines()) if rec.exists() else set()
    for f in sorted(out_dir.iterdir(), key=lambda p: p.stat().st_mtime):
        if f.name.startswith(("_tmp_", ".")) or f.suffix not in (".mp4", ".txt") or f.name in copied:
            continue
        try:
            shutil.copy2(f, dest / f.name)
        except OSError as e:
            log.info("copy to %s failed: %s", dest, e)
            return
        with open(rec, "a", encoding="utf-8") as r:
            r.write(f.name + "\n")
        if f.suffix == ".mp4":
            log.info("COPIED to %s", dest / f.name)


def pending_for(cfg, sh, out_dir) -> list[dict]:
    """Clips of this channel without a short yet, newest first (top clips only, not maybe/)."""
    done_f = out_dir / ".done.txt"
    done = set(done_f.read_text(encoding="utf-8").split()) if done_f.exists() else set()
    metas = []
    for f in cfg["paths"]["clips_dir"].glob("*.json"):
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if m.get("name") and m["name"] not in done and m.get("duration", 0) >= sh.get("min_seconds", 8):
            metas.append(m)
    return sorted(metas, key=lambda m: m["start_ms"], reverse=True)


def run_pass(only, limit, log) -> int:
    """Take turns between streamers: each round makes `share` shorts per channel
    (Lacy 2, others 1 by default), so one busy channel can't starve the rest.
    A channel's list is refreshed every round, so brand-new clips go first."""
    chans = []
    for cfg in channel_configs():
        sh = cfg.get("shorts", {})
        ch = cfg["stream"]["channel"]
        if not sh.get("enabled", True) or "cam_box" not in sh or (only and ch not in only):
            continue
        out_dir = OUT_ROOT / safe_filename(sh.get("display_name", ch))
        out_dir.mkdir(parents=True, exist_ok=True)
        sync_copies(sh, out_dir, log)          # also catches shorts made before copy_to was set
        chans.append((cfg, sh, out_dir))
    made = 0
    while True:
        did = 0
        for cfg, sh, out_dir in chans:
            for m in pending_for(cfg, sh, out_dir)[:sh.get("share", 1)]:
                if limit and made >= limit:
                    return made
                t0 = time.time()
                out = make_one(cfg, sh, m, out_dir, log)
                with open(out_dir / ".done.txt", "a", encoding="utf-8") as f:   # also on failure
                    f.write(m["name"] + "\n")
                did += 1
                if out:
                    made += 1
                    log.info("SHORT READY %s (%.0fs)", out.relative_to(ROOT), time.time() - t0)
                    sync_copies(sh, out_dir, log)
        if not did:
            return made


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--watch", action="store_true", help="keep checking for new clips every minute")
    ap.add_argument("--only", nargs="*", help="channel names (default: all)")
    ap.add_argument("--limit", type=int, default=0, help="stop after making this many")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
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
