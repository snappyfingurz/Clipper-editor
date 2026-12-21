"""twitch_vod.py — details and chat replay of a past Twitch broadcast (VOD).

Standard library only. Uses Twitch's public web API (the one twitch.tv itself calls),
anonymously: no account or API key.

    python twitch_vod.py 2934045907          # print the VOD's details and its chat
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

GQL = "https://gql.twitch.tv/gql"
CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"     # twitch.tv's own public web client id
COMMENTS_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"
HEADERS = {"Client-Id": CLIENT_ID, "Content-Type": "application/json",
           "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


class VodError(Exception):
    pass


def vod_id_from(s: str) -> str | None:
    """'2934045907', 'twitch.tv/videos/2934045907?t=1h2m' -> '2934045907'."""
    s = s.strip()
    if s.isdigit():
        return s
    m = re.search(r"twitch\.tv/(?:\w+/)?(?:videos?|v)/(\d+)", s)
    return m.group(1) if m else None


def _post(body, retries: int = 5):
    data = json.dumps(body).encode("utf-8")
    for attempt in range(retries):
        try:
            req = urllib.request.Request(GQL, data=data, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if attempt == retries - 1:
                raise VodError(f"Twitch didn't answer: {e}") from e
            time.sleep(2 * (attempt + 1))


def iso_epoch(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def vod_info(vod_id: str) -> dict:
    """{id, title, duration, start (UTC epoch), channel (login), display_name, url}."""
    q = ('query{video(id:"%s"){title lengthSeconds createdAt '
         'owner{login displayName}}}' % vod_id)
    res = _post({"query": q})
    v = ((res or {}).get("data") or {}).get("video")
    if not v:
        raise VodError(f"Twitch VOD {vod_id} not found (deleted, sub-only or wrong number?)")
    owner = v.get("owner") or {}
    return {"id": vod_id, "title": v.get("title") or "", "duration": float(v.get("lengthSeconds") or 0),
            "start": iso_epoch(v["createdAt"]), "channel": (owner.get("login") or "").lower(),
            "display_name": owner.get("displayName") or owner.get("login") or "",
            "url": f"https://www.twitch.tv/videos/{vod_id}"}


def _record(node: dict) -> dict | None:
    frags = (node.get("message") or {}).get("fragments") or []
    text = " ".join("".join(f.get("text", "") for f in frags).split())
    if not text:
        return None
    user = ((node.get("commenter") or {}).get("login") or "").lower()
    rec = {"user": user, "text": text, "type": "msg"}
    emotes = sum(1 for f in frags if f.get("emote"))
    if emotes:
        rec["emotes"] = emotes
        if all(f.get("emote") or not f.get("text", "").strip() for f in frags):
            rec["emote_only"] = True
    return rec


def _page(vod_id: str, cursor: str | None, offset: int) -> tuple[list, bool]:
    var = {"videoID": vod_id}
    if cursor:
        var["cursor"] = cursor
    else:
        var["contentOffsetSeconds"] = offset
    res = _post([{"operationName": "VideoCommentsByOffsetOrCursor", "variables": var,
                  "extensions": {"persistedQuery": {"version": 1, "sha256Hash": COMMENTS_HASH}}}])
    res = res[0] if isinstance(res, list) else res
    if res.get("errors"):
        raise VodError("; ".join(e.get("message", "?") for e in res["errors"]))
    comments = ((((res.get("data") or {}).get("video") or {}).get("comments")) or {})
    return comments.get("edges") or [], bool((comments.get("pageInfo") or {}).get("hasNextPage"))


def _slice(vod_id: str, start: int, end: int, done: dict) -> list[tuple[int, str, dict]]:
    """Every message with start <= offset < end, by stepping through time offsets.
    (Twitch refuses anonymous cursor paging; each offset page holds ~50-60 messages
    from just before that second on, so overlapping pages miss nothing. The one limit:
    if a single second has more messages than a page, only about a page of them is
    reachable; that's still a huge spike for the detector.)"""
    out, seen, offset, stuck = [], set(), start, 0
    while offset < end:
        edges, more = _page(vod_id, None, offset)
        top, new = offset, 0
        for e in edges:
            n = e.get("node") or {}
            off = float(n.get("contentOffsetSeconds") or 0)
            top = max(top, int(off))
            if not (start <= off < end) or n.get("id") in seen:
                continue
            seen.add(n.get("id"))
            new += 1
            rec = _record(n)
            if rec:
                out.append((int(off * 1000), n.get("id") or "", rec))
        done[start] = top - start
        if not edges or not more:
            break
        # a page inside one very busy second repeats itself: step past that second
        stuck = stuck + 1 if (top <= offset or new == 0) else 0
        offset = top + 1 if stuck else top
        if stuck > 30:
            break
    done[start] = end - start
    return out


def chat_messages(vod_id: str, progress=None, duration: float | None = None, workers: int = 12):
    """Yield (video_offset_ms, record) for the VOD's whole chat replay, in time order.
    The VOD is split into `workers` time slices downloaded at the same time
    (a 6-hour stream takes a few minutes instead of an hour)."""
    from concurrent.futures import ThreadPoolExecutor
    if duration is None:
        duration = vod_info(vod_id)["duration"]
    total = int(duration) + 1
    n = max(1, min(workers, total // 300 or 1))          # slices of at least 5 minutes
    bounds = [total * i // n for i in range(n + 1)]
    done: dict[int, int] = {}
    with ThreadPoolExecutor(n) as pool:
        futs = [pool.submit(_slice, vod_id, bounds[i], bounds[i + 1], done) for i in range(n)]
        while progress and not all(f.done() for f in futs):
            progress(sum(done.values()) * 1000)
            time.sleep(2)
        rows = [r for f in futs for r in f.result()]      # raises the first error, if any
    rows.sort(key=lambda r: r[0])
    for off, _, rec in rows:
        yield off, rec


# ------------------------------------------------------------ viewer clips ----
CLIP_FIELDS = "id title viewCount createdAt durationSeconds videoOffsetSeconds video{id}"


def viewer_clips(vod_id: str, channel: str) -> list[dict]:
    """Clips that viewers made of this VOD: [{offset, duration, views, title}] by offset.

    Twitch only lets anonymous requests see the first page (~100 most-viewed clips) of a
    channel's clips for each period, so this asks for the last day, week, month and all
    time and keeps the ones from this VOD. Recent streams are covered well; for old
    streams only their most popular clips show up."""
    seen, out = set(), []
    for period in ("LAST_DAY", "LAST_WEEK", "LAST_MONTH", "ALL_TIME"):
        q = ('query{user(login:"%s"){clips(first:100, criteria:{period:%s, sort:VIEWS_DESC})'
             '{edges{node{%s}}}}}' % (channel, period, CLIP_FIELDS))
        try:
            res = _post({"query": q})
        except VodError:
            continue
        clips = ((((res or {}).get("data") or {}).get("user") or {}).get("clips")) or {}
        for e in clips.get("edges") or []:
            n = e.get("node") or {}
            if n.get("id") in seen or (n.get("video") or {}).get("id") != str(vod_id):
                continue
            if n.get("videoOffsetSeconds") is None:
                continue
            seen.add(n["id"])
            out.append({"offset": float(n["videoOffsetSeconds"]), "duration": float(n.get("durationSeconds") or 30),
                        "views": int(n.get("viewCount") or 0), "title": n.get("title") or ""})
    return sorted(out, key=lambda c: c["offset"])


def group_clips(clips: list[dict], gap: float = 15) -> list[dict]:
    """Clips of the same moment (overlapping, or < gap s apart) -> one group:
    {start, end, count, views, title (of the most-viewed clip)}."""
    groups: list[dict] = []
    for c in sorted(clips, key=lambda c: c["offset"]):
        a, b = c["offset"], c["offset"] + c["duration"]
        g = groups[-1] if groups else None
        if g and a <= g["end"] + gap:
            g["end"] = max(g["end"], b)
            g["count"] += 1
            g["views"] += c["views"]
            if c["views"] > g["_top"]:
                g["_top"], g["title"] = c["views"], c["title"]
        else:
            groups.append({"start": a, "end": b, "count": 1, "views": c["views"],
                           "title": c["title"], "_top": c["views"]})
    for g in groups:
        g.pop("_top")
    return groups


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    vid = vod_id_from(sys.argv[1]) if len(sys.argv) > 1 else None
    if not vid:
        sys.exit(__doc__)
    print(json.dumps(vod_info(vid), indent=2))
    n = 0
    for off, rec in chat_messages(vid):
        n += 1
        print(f"{off / 1000:8.1f}s", rec["user"], ":", rec["text"])
    print(n, "messages")
