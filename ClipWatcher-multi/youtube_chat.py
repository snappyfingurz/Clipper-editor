"""youtube_chat.py — read YouTube live chat (live streams AND the chat replay of ended ones).

Standard library only. It talks to the same endpoints the youtube.com chat window
uses, so no API key or Google account is needed and there is no daily quota.

Messages come out in the same shape chat.py writes for Twitch, so detector.py,
replay.py and vod_clips.py work on them unchanged:
    {"ts": <ms>, "user": "...", "text": "...", "type": "msg", "emotes": n, "emote_only": bool}
YouTube "gift memberships" are written as type "submysterygift" (scoring pauses briefly,
like a Twitch gift bomb); new memberships as type "sub".

    python youtube_chat.py live   <channel or video URL>   # print live messages
    python youtube_chat.py replay <video URL or id>        # print an ended stream's chat
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
           "Cookie": "CONSENT=YES+cb; SOCS=CAI"}   # skip the EU cookie-consent page (declines tracking)
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


class NotLive(Exception):
    """The channel isn't streaming right now."""


class ChatUnavailable(Exception):
    """This video has no chat (or no chat replay)."""


# ------------------------------------------------------------------- http ----
def get(url: str, timeout: float = 20) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def post_json(url: str, body: dict, timeout: float = 20) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={**HEADERS, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def page_json(html: str, name: str) -> dict | None:
    """The `ytInitialData = {...}` style object embedded in a YouTube page."""
    for pat in (f'var {name} = ', f'window["{name}"] = ', f'{name} = '):
        i = html.find(pat)
        if i >= 0:
            try:
                return json.JSONDecoder().raw_decode(html, i + len(pat))[0]
            except json.JSONDecodeError:
                continue
    return None


def first_continuation(d) -> str | None:
    """Continuation token from a {"xxxContinuationData": {"continuation": ...}} item."""
    if isinstance(d, dict):
        for v in d.values():
            if isinstance(v, dict) and isinstance(v.get("continuation"), str):
                return v["continuation"]
    return None


# --------------------------------------------------------------- video id ----
def video_id_from(s: str) -> str | None:
    """11-character id from a watch / youtu.be / live / shorts URL, or the id itself."""
    s = s.strip()
    if VIDEO_ID.match(s):
        return s
    u = urllib.parse.urlparse(s if "://" in s else "https://" + s)
    if "youtu.be" in u.netloc:
        cand = u.path.strip("/").split("/")[0]
        return cand if VIDEO_ID.match(cand) else None
    q = urllib.parse.parse_qs(u.query).get("v")
    if q and VIDEO_ID.match(q[0]):
        return q[0]
    m = re.match(r"^/(?:live|shorts|embed)/([A-Za-z0-9_-]{11})", u.path)
    return m.group(1) if m else None


def find_live_video(channel_url: str) -> str:
    """Video id of the stream that's live on this channel now. Raises NotLive."""
    html = get(channel_url.rstrip("/") + "/live")
    m = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})"', html)
    if not m:
        raise NotLive("not live")
    # an upcoming (scheduled) stream also has a watch page; only take one that's on air
    if not re.search(r'"isLiveNow"\s*:\s*true|"isLive"\s*:\s*true', html):
        raise NotLive("stream scheduled but not started")
    return m.group(1)


# ------------------------------------------------------------ chat client ----
class _Client:
    """The bits of YouTube's web-client config a chat request needs."""

    def __init__(self, html: str):
        key = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', html)
        ver = re.search(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([^"]+)"', html) \
            or re.search(r'"clientVersion"\s*:\s*"([^"]+)"', html)
        vis = re.search(r'"VISITOR_DATA"\s*:\s*"([^"]+)"', html)
        self.key = key.group(1) if key else None
        client = {"clientName": "WEB", "clientVersion": ver.group(1) if ver else "2.20241201.00.00",
                  "hl": "en", "gl": "US"}
        if vis:
            client["visitorData"] = vis.group(1)
        self.context = {"client": client}

    def call(self, endpoint: str, body: dict) -> dict:
        url = f"https://www.youtube.com/youtubei/v1/live_chat/{endpoint}?prettyPrint=false"
        if self.key:
            url += "&key=" + self.key
        return post_json(url, {"context": self.context, **body})


def _all_chat_continuation(renderer: dict) -> str | None:
    """YouTube opens chat on "Top chat" (filtered). Switch to the unfiltered "Live chat"."""
    try:
        items = (renderer["header"]["liveChatHeaderRenderer"]["viewSelector"]
                 ["sortFilterSubMenuRenderer"]["subMenuItems"])
    except (KeyError, TypeError):
        items = []
    for it in items[1:] + items[:1]:          # the second entry is the full chat
        c = first_continuation(it.get("continuation", {}))
        if c:
            return c
    for it in renderer.get("continuations", []):
        c = first_continuation(it)
        if c:
            return c
    return None


# ---------------------------------------------------------------- parsing ----
def _text(runs_obj) -> tuple[str, int, bool]:
    """(text, emoji count, emoji-only) from a {"runs": [...]} message."""
    if not isinstance(runs_obj, dict):
        return "", 0, False
    if "simpleText" in runs_obj:
        return runs_obj["simpleText"], 0, False
    parts, emotes, other = [], 0, False
    for r in runs_obj.get("runs", []):
        if "emoji" in r:
            e = r["emoji"]
            emotes += 1
            if e.get("isCustomEmoji"):          # channel emote ":lacyLUL:" -> "lacyLUL"
                sc = (e.get("shortcuts") or [e.get("emojiId", "")])[0]
                parts.append(f" {sc.strip(':')} ")
            else:
                parts.append(e.get("emojiId") or (e.get("shortcuts") or [""])[0])
        else:
            t = r.get("text", "")
            if t.strip():
                other = True
            parts.append(t)
    return " ".join("".join(parts).split()), emotes, emotes > 0 and not other


def _author(r: dict) -> str:
    name = (r.get("authorName") or {}).get("simpleText", "") or r.get("authorExternalChannelId", "")
    return name.lstrip("@").lower()


def parse_item(item: dict) -> dict | None:
    """One chat item (from an addChatItemAction) -> a chat.jsonl record without "ts" set
    from the video ("ts" here is the real send time)."""
    if not isinstance(item, dict) or not item:
        return None
    kind, r = next(iter(item.items()))
    if not isinstance(r, dict):
        return None
    ts = int(r.get("timestampUsec", 0)) // 1000 or int(time.time() * 1000)
    if kind in ("liveChatTextMessageRenderer", "liveChatPaidMessageRenderer"):
        text, emotes, only = _text(r.get("message"))
        if not text:
            return None
        rec = {"ts": ts, "user": _author(r), "text": text, "type": "msg", "id": r.get("id", "")}
        if emotes:
            rec["emotes"] = emotes
        if only:
            rec["emote_only"] = True
        return rec
    if kind == "liveChatPaidStickerRenderer":
        return {"ts": ts, "user": _author(r), "text": "sticker", "type": "msg", "emotes": 1,
                "emote_only": True, "id": r.get("id", "")}
    if kind == "liveChatMembershipItemRenderer":
        return {"ts": ts, "user": _author(r), "text": "", "type": "sub", "id": r.get("id", "")}
    if kind == "liveChatSponsorshipsGiftPurchaseAnnouncementRenderer":
        h = (r.get("header") or {}).get("liveChatSponsorshipsHeaderRenderer", {})
        return {"ts": ts, "user": _author(h), "text": "", "type": "submysterygift", "id": r.get("id", "")}
    return None


def _items(actions: list) -> list[dict]:
    out = []
    for a in actions or []:
        add = a.get("addChatItemAction")
        if add:
            out.append(add.get("item", {}))
    return out


# ------------------------------------------------------------------- live ----
def live_messages(video_id: str, should_stop=lambda: False):
    """Yield chat records of a live stream as they arrive. Ends when the chat closes."""
    html = get(f"https://www.youtube.com/live_chat?is_popout=1&v={video_id}")
    data = page_json(html, "ytInitialData") or {}
    renderer = (data.get("contents") or {}).get("liveChatRenderer")
    if not renderer:
        raise ChatUnavailable("chat is turned off for this stream")
    client = _Client(html)
    cont = _all_chat_continuation(renderer)
    seen: deque = deque(maxlen=5000)
    seen_set: set = set()
    while cont and not should_stop():
        t0 = time.time()
        res = client.call("get_live_chat", {"continuation": cont})
        lcc = (res.get("continuationContents") or {}).get("liveChatContinuation") or {}
        for item in _items(lcc.get("actions")):
            rec = parse_item(item)
            if not rec or rec["id"] in seen_set:
                continue
            if len(seen) == seen.maxlen:
                seen_set.discard(seen[0])
            seen.append(rec["id"])
            seen_set.add(rec["id"])
            yield rec
        cont, wait_ms = None, 3000
        for c in lcc.get("continuations", []):
            for v in c.values():
                if isinstance(v, dict) and v.get("continuation"):
                    cont = v["continuation"]
                    wait_ms = int(v.get("timeoutMs", wait_ms))
                    break
            if cont:
                break
        # YouTube says how long to wait; stay between 1 and 6 s so busy chats aren't late
        time.sleep(max(0.0, min(6.0, max(1.0, wait_ms / 1000)) - (time.time() - t0)))


# ----------------------------------------------------------------- replay ----
def replay_messages(video_id: str, progress=None):
    """Yield (video_offset_ms, record) for the whole chat replay of an ended stream.
    progress(offset_ms) is called after each page. Raises ChatUnavailable."""
    html = get(f"https://www.youtube.com/watch?v={video_id}")
    data = page_json(html, "ytInitialData") or {}
    try:
        renderer = data["contents"]["twoColumnWatchNextResults"]["conversationBar"]["liveChatRenderer"]
    except (KeyError, TypeError):
        raise ChatUnavailable("no chat replay for this video (not a past live stream, "
                              "or the replay is turned off)") from None
    if not renderer.get("isReplay", True) or re.search(r'"isLiveNow"\s*:\s*true', html):
        raise ChatUnavailable("this stream is still live; its chat replay exists once it ends")
    # The watch page's own "Live chat replay" token is an incomplete stub; its default token
    # (Top chat) works. Open the replay window with it to get the full-chat token.
    client = _Client(html)
    cont = first_continuation((renderer.get("continuations") or [{}])[0])
    try:
        page = get(f"https://www.youtube.com/live_chat_replay?continuation={urllib.parse.quote(cont)}")
        lcc0 = ((page_json(page, "ytInitialData") or {}).get("continuationContents") or {}) \
            .get("liveChatContinuation") or {}
        full = _all_chat_continuation(lcc0) if lcc0.get("header") else None
        if full:
            cont, client = full, _Client(page)
    except (urllib.error.URLError, OSError, ValueError):
        pass                                     # keep the Top-chat token: still a usable replay
    if not cont:
        raise ChatUnavailable("no chat replay for this video")
    offset, empty, seen = 0, 0, set()
    while cont:
        try:
            res = client.call("get_live_chat_replay", {
                "continuation": cont, "currentPlayerState": {"playerOffsetMs": str(offset)}})
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and empty < 5:
                empty += 1
                time.sleep(5 * empty)
                continue
            raise
        lcc = (res.get("continuationContents") or {}).get("liveChatContinuation") or {}
        actions = lcc.get("actions") or []
        got = 0
        for a in actions:
            rep = a.get("replayChatItemAction") or {}
            off = int(rep.get("videoOffsetTimeMsec", offset) or offset)
            for item in _items(rep.get("actions")):
                rec = parse_item(item)
                if rec and rec["id"] not in seen:
                    seen.add(rec["id"])
                    offset = max(offset, off)
                    got += 1
                    yield off, rec
        if progress:
            progress(offset)
        nxt = None
        for c in lcc.get("continuations", []):
            if "liveChatReplayContinuationData" in c:
                nxt = c["liveChatReplayContinuationData"].get("continuation")
        if not actions or not nxt:
            break
        cont = nxt


# -------------------------------------------------------------------- cli ----
def _cli():
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 3 or sys.argv[1] not in ("live", "replay"):
        sys.exit(__doc__)
    mode, target = sys.argv[1], sys.argv[2]
    vid = video_id_from(target)
    if mode == "live":
        if not vid:
            url = target if target.startswith("http") else f"https://www.youtube.com/@{target.lstrip('@')}"
            vid = find_live_video(url)
        print("live video:", vid)
        for rec in live_messages(vid):
            print(time.strftime("%H:%M:%S", time.localtime(rec["ts"] / 1000)), rec["type"],
                  rec["user"], ":", rec["text"])
    else:
        n = 0
        for off, rec in replay_messages(vid):
            n += 1
            print(f"{off / 1000:8.1f}s", rec["type"], rec["user"], ":", rec["text"])
        print(n, "messages")


if __name__ == "__main__":
    _cli()
