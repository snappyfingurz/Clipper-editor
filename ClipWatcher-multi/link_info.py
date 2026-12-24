#!/usr/bin/env python3
"""link_info.py — what is this link? Prints one JSON object.

    python link_info.py https://www.twitch.tv/somestreamer
    python link_info.py https://www.youtube.com/watch?v=XXXXXXXXXXX

    {"kind": "channel" | "video",      a channel (or something live on it), or a finished video
     "platform": "twitch" | "youtube",
     "channel": "...", "channel_id": "UC..." (YouTube), "display": "Name",
     "live": true | false, "upcoming": true (a scheduled stream), "title": "...",
     "link": "..."}                    the video to clip (kind "video" only)
    {"error": "..."}                   in plain words

A link to a stream that is live right now counts as its channel: that's what the recorder follows.
Standard library only, no API keys.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse

import twitch_vod
import youtube_chat as yt


class LinkError(Exception):
    pass


HELP = "Paste a Twitch or YouTube link: a channel, a live stream or a finished video."
TWITCH_PAGES = {"directory", "videos", "settings", "subscriptions", "downloads", "p", "jobs", "turbo", "search", "wallet"}


def twitch_channel(name: str) -> dict:
    name = name.lower()
    if not re.fullmatch(r"[a-z0-9_]{2,25}", name):
        raise LinkError(f"“{name}” isn't a Twitch channel name.")
    q = 'query{user(login:"%s"){login displayName stream{title type}}}' % name
    u = ((twitch_vod._post({"query": q}, retries=2) or {}).get("data") or {}).get("user")
    if not u:
        raise LinkError(f"There's no Twitch channel called “{name}”.")
    s = u.get("stream")
    return {"kind": "channel", "platform": "twitch", "channel": u["login"], "display": u.get("displayName") or u["login"],
            "live": bool(s), "title": (s or {}).get("title") or ""}


def twitch(u: urllib.parse.ParseResult, link: str) -> dict:
    parts = [p for p in u.path.split("/") if p]
    vid = twitch_vod.vod_id_from("twitch.tv" + u.path)
    if vid:
        v = twitch_vod.vod_info(vid)
        return {"kind": "video", "platform": "twitch", "channel": v["channel"], "display": v["display_name"],
                "live": False, "title": v["title"], "link": v["url"]}
    if "clips.twitch.tv" in u.netloc or "clip" in parts:
        raise LinkError("That's already a clip. Paste the whole stream or the channel instead.")
    if not parts or parts[0].lower() in TWITCH_PAGES:
        raise LinkError(HELP)
    return twitch_channel(parts[0])


def youtube_page(url: str) -> str:
    try:
        return yt.get(url)
    except urllib.error.HTTPError as e:
        raise LinkError("YouTube can't find that page. Check the link." if e.code == 404
                        else f"YouTube didn't answer (error {e.code}). Try again in a minute.") from e


def handle_from(url: str) -> str:
    m = re.search(r"/(@[^/?#]+)", urllib.parse.unquote(url or ""))
    return m.group(1) if m else ""


def youtube_channel(url: str) -> dict:
    html = youtube_page(url)
    meta = (yt.page_json(html, "ytInitialData") or {}).get("metadata", {}).get("channelMetadataRenderer") or {}
    cid = meta.get("externalId") or ""
    if not cid:
        raise LinkError("That isn't a YouTube channel. " + HELP)
    channel = handle_from(meta.get("vanityChannelUrl", "")) or cid
    live = True
    try:
        yt.find_live_video(f"https://www.youtube.com/channel/{cid}")
    except (yt.NotLive, urllib.error.URLError, OSError):
        live = False
    return {"kind": "channel", "platform": "youtube", "channel": channel, "channel_id": cid,
            "display": meta.get("title") or channel.lstrip("@"), "live": live, "title": ""}


def youtube_video(vid: str) -> dict:
    url = f"https://www.youtube.com/watch?v={vid}"
    html = youtube_page(url)
    pr = yt.page_json(html, "ytInitialPlayerResponse") or {}
    d = pr.get("videoDetails") or {}
    if not d:
        why = (pr.get("playabilityStatus") or {}).get("reason") or "it may be private or deleted"
        raise LinkError(f"YouTube won't show that video: {why}.")
    micro = (pr.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    cid = d.get("channelId") or ""
    out = {"platform": "youtube", "channel": handle_from(micro.get("ownerProfileUrl", "")) or cid, "channel_id": cid,
           "display": d.get("author") or cid, "title": d.get("title") or ""}
    live = bool(d.get("isLive") or (micro.get("liveBroadcastDetails") or {}).get("isLiveNow"))
    if live or d.get("isUpcoming"):
        out.update(kind="channel", live=live, upcoming=not live)
        if live:
            try:       # the recorder follows the channel's main stream: say so if that's another one
                other = yt.find_live_video(f"https://www.youtube.com/channel/{cid}")
            except (yt.NotLive, urllib.error.URLError, OSError):
                other = None
            if other and other != vid:
                out["other_stream"] = True
        return out
    return {**out, "kind": "video", "live": False, "link": url}


def youtube(u: urllib.parse.ParseResult, link: str) -> dict:
    vid = yt.video_id_from(link)
    if vid:
        return youtube_video(vid)
    parts = [p for p in u.path.split("/") if p]
    if "youtu.be" in u.netloc or not parts:
        raise LinkError(HELP)
    if parts[0] == "playlist":
        raise LinkError("That's a playlist. Paste one video from it, or the channel.")
    if parts[0].startswith("@"):
        return youtube_channel(f"https://www.youtube.com/{urllib.parse.quote(urllib.parse.unquote(parts[0]))}")
    if parts[0] in ("channel", "c", "user") and len(parts) > 1:
        return youtube_channel(f"https://www.youtube.com/{parts[0]}/{urllib.parse.quote(urllib.parse.unquote(parts[1]))}")
    raise LinkError(HELP)


def look(link: str) -> dict:
    link = link.strip()
    if not link:
        raise LinkError(HELP)
    if re.fullmatch(r"@[\w.\-·]{2,60}", link):            # a bare @handle is YouTube's way of writing it
        return youtube_channel(f"https://www.youtube.com/{urllib.parse.quote(link)}")
    if re.fullmatch(r"\w{2,25}", link):                   # a bare name: a Twitch channel
        return twitch_channel(link)
    u = urllib.parse.urlparse(link if "://" in link else "https://" + link)
    host = (u.hostname or "").lower()
    if host == "twitch.tv" or host.endswith(".twitch.tv"):
        return twitch(u, link)
    if host in ("youtu.be", "youtube.com") or host.endswith(".youtube.com"):
        return youtube(u, link)
    raise LinkError("Only Twitch and YouTube links work. " + HELP)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        out = look(sys.argv[1] if len(sys.argv) > 1 else "")
    except (LinkError, twitch_vod.VodError) as e:
        out = {"error": str(e)}
    except (urllib.error.URLError, OSError):
        out = {"error": "Couldn't reach Twitch or YouTube. Check your internet connection and try again."}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
