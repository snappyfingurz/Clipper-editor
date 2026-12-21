"""ai_hooks.py — Claude writes the on-screen hook + post title for each short.

Claude reads what the streamer said (timed transcript, peak marked), what chat
spammed, and the kind of moment, then writes:
  hook  : the big centre caption — a curiosity hook that makes viewers stay to the end
  title : the post title / file name (different from the hook)
It runs through the Claude Code tool bundled with the Claude app (headless `-p` mode,
signed in with the user's Claude account). Results are cached per clip, and anything
unusable (no login, timeout, blocked word) falls back to the rule-based captions.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

MODEL = "claude-opus-5-5"
TIMEOUT = 180

PROMPT = """You write the on-screen text for a vertical short (TikTok / Reels / Shorts) cut from a live stream of {streamer}{playing}.

The clip is {duration:.0f} seconds long. The reaction peaks around {peak:.0f}s into the clip.
Type of moment (from chat + audio): {kind}.
What chat spammed during it: {chat}

What the streamer said (timestamps = seconds into the clip; the peak is marked):
{transcript}

Write two things:
1. "hook": the big caption shown in the middle of the video for the whole clip. Its only job is to make the viewer keep watching to the end. Make it a curiosity gap or a tease of the payoff, based on what actually happens. Don't spoil the punchline, and don't describe events that aren't in the transcript or chat. Max 9 words, written like a real viral clip page (casual, punchy, a bit unhinged is fine). You may end it with 1-2 fitting emoji.
2. "title": the post caption/title. Max 70 characters, different wording from the hook, includes the name "{name}", may end with one emoji.

Hard rules: no insults or negative portrayal of the streamer, no slurs, nothing sexual or explicit, no hashtags, no quotation of slurs or swears. Refer to the streamer as "{name}" (pronoun: {pronoun}).

Reply with ONLY a JSON object: {{"hook": "...", "title": "..."}}"""


def find_claude() -> str | None:
    """Newest Claude Code executable bundled with the Claude desktop app (or `claude` on PATH)."""
    from shutil import which
    if which("claude"):
        return which("claude")
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    found = sorted(base.glob("*/claude-code/*/*/claude.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(found[0]) if found else None


def _transcript(caps, peak_t: float, limit: int = 60) -> str:
    lines = []
    for a, b, t in caps[:limit]:
        mark = "   <-- PEAK" if a - 2 <= peak_t <= b + 2 else ""
        lines.append(f"[{a:5.1f}s] {t}{mark}")
    return "\n".join(lines) or "(the streamer said nothing clear - work from the chat and the moment type)"


def write(m: dict, caps, name: str, subject: str, delay: float, cache_file: Path, block_re=None,
          log=None, game: str = "") -> tuple[str, str] | None:
    """(hook, title) from Claude, or None to fall back. Cached in cache_file (JSON per clip)."""
    cache = {}
    if cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
    if m["name"] in cache:
        c = cache[m["name"]]
        return c["hook"], c["title"]
    exe = find_claude()
    if not exe:
        return None
    start = (m.get("video_ranges") or [[m["start_ms"] / 1000 - delay]])[0][0]
    peak_t = m.get("peak_ms", m["start_ms"]) / 1000 - delay - start
    chat = ", ".join(f'"{x["text"]}" x{x.get("count", 1)}' for x in m.get("top_messages", [])[:5]) or "(nothing notable)"
    she = subject.lower() in ("she", "her")
    prompt = PROMPT.format(streamer=name, playing=f" playing {game}" if game else "",
                           duration=m.get("duration", 30), peak=peak_t, kind=m.get("dominant", "hype"),
                           chat=chat, transcript=_transcript(caps, peak_t), name=name,
                           pronoun="she/her" if she else "he/him")
    try:
        r = subprocess.run([exe, "-p", "--model", MODEL, "--output-format", "text"], input=prompt,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=TIMEOUT, cwd=tempfile.gettempdir())   # temp cwd: no project files loaded
    except (OSError, subprocess.TimeoutExpired) as e:
        if log:
            log.info("AI hook skipped for %s: %s", m["name"], e)
        return None
    out = (r.stdout or "").strip()
    match = re.search(r"\{.*\}", out, re.S)
    if r.returncode != 0 or not match:
        if log:
            log.info("AI hook unavailable for %s: %s", m["name"], (out or r.stderr)[-200:])
        return None
    try:
        data = json.loads(match.group(0))
        hook, title = str(data["hook"]).strip(), str(data["title"]).strip()
    except (ValueError, KeyError):
        return None
    if not hook or not title or len(hook) > 90 or len(title) > 100:
        return None
    if block_re and (block_re.search(hook) or block_re.search(title)):
        if log:
            log.info("AI hook for %s blocked by the word filter; using fallback", m["name"])
        return None
    cache[m["name"]] = {"hook": hook, "title": title}
    tmp = cache_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, cache_file)
    return hook, title
