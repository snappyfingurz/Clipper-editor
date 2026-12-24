#!/usr/bin/env python3
"""vod_clips.py — clips + ready-to-post shorts from a stream that has ALREADY ENDED.
Works for Twitch past broadcasts and YouTube past live streams (or any YouTube video with chat replay).

    python vod_clips.py https://www.twitch.tv/videos/2934045907
    python vod_clips.py https://www.youtube.com/watch?v=XXXXXXXXXXX --top 8
    python vod_clips.py <link> --top auto         # as many clips as the stream has good moments
    python vod_clips.py <link> --dry-run          # only list the moments it would clip
    python vod_clips.py <link> --config channels/clix/config.toml

How it finds moments (--mode):
  chat   (default) downloads the stream's chat replay and runs the SAME detector as live
         clipping (laughs, "NO WAY", emote walls...), using that channel's settings.
         A video without chat (a normal upload) is searched by its sound instead: laughing,
         screaming and its loudest spots, plus YouTube's "Most replayed" graph.
  video  no chat needed: webcam movement + loud audio (like av.py) and laughing/screaming +
         on-screen game events (events.py). Needs --analysis, a low-res copy of the whole
         stream (e.g. streamlink <link> 360p -o low.ts).
In chat mode the best candidates are also checked in a small copy of just their stretch of
video: real laughing/screaming and game events (big banners like "VICTORY"/"YOU DIED", counter jumps) rank them
higher, music most of the way ranks them lower (--no-events skips this).
Twitch: clips viewers already made of the stream rank those moments higher, and moments
viewers clipped but chat missed are added (--no-viewer-clips turns this off).
YouTube also has a "Most replayed" graph: chat moments people rewatched rank higher, and if
chat finds fewer than --top moments the most-rewatched spots fill the rest.

Only the chosen moments are downloaded (full quality, 1080p), never the whole stream.
Clips go to the channel's clips folder (+ index.md), shorts to "ready to upload\\<Streamer>\\".
The channel's settings come from the config whose [stream] channel matches the stream's
channel; without a match the main config.toml is used (with a warning).
The chat replay is saved in vod\\, so you can tune with: python replay.py vod\\<name>.chat.jsonl
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cutter
import make_shorts as ms
from common import (ROOT, channel_name, channel_url, load_config, platform, read_jsonl,
                    setup_logging, video_codec_args, yt_dlp_cmd)

# H.264 first: it decodes fast and reliably everywhere (YouTube's AV1/VP9 can be slow or
# fail in some ffmpeg builds); then anything up to 1080p; then anything at all.
YT_FORMAT = ("bv*[height<=1080][vcodec^=avc1]+ba[acodec^=mp4a]/bv*[height<=1080][vcodec^=avc1]+ba"
             "/bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b")


def hms(t: float) -> str:
    t = max(0, int(t))
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


# ------------------------------------------------------------- the stream ----
def identify(target: str) -> tuple[str, str]:
    import twitch_vod
    import youtube_chat
    tid = twitch_vod.vod_id_from(target)
    if tid:
        return "twitch", tid
    yid = youtube_chat.video_id_from(target) if ("youtu" in target or len(target.strip()) == 11) else None
    if yid:
        return "youtube", yid
    sys.exit(f"Not a Twitch VOD or YouTube video link: {target}\n"
             "Examples: https://www.twitch.tv/videos/2934045907   https://www.youtube.com/watch?v=XXXXXXXXXXX")


def yt_info(ytdlp: list[str], vid: str) -> dict:
    r = subprocess.run([*ytdlp, "-J", "--no-warnings", "--skip-download", "--no-playlist",
                        f"https://www.youtube.com/watch?v={vid}"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if r.returncode != 0:
        sys.exit(f"yt-dlp couldn't read this video:\n{r.stderr.strip()[-800:]}")
    j = json.loads(r.stdout)
    if j.get("live_status") in ("is_live", "is_upcoming"):
        sys.exit("This YouTube stream is still live (or hasn't started). Use watch.py for live streams, "
                 "or run this again once it has ended.")
    start = j.get("release_timestamp") or j.get("timestamp") or (time.time() - (j.get("duration") or 0))
    handle = (j.get("uploader_id") or "").lstrip("@")
    return {"id": vid, "title": j.get("title") or "", "duration": float(j.get("duration") or 0),
            "start": float(start), "channel": handle.lower() or (j.get("channel_id") or "").lower(),
            "channel_id": j.get("channel_id") or "", "display_name": j.get("channel") or j.get("uploader") or handle,
            "url": f"https://www.youtube.com/watch?v={vid}", "heatmap": j.get("heatmap") or [],
            "was_live": j.get("live_status") == "was_live"}


def pick_config(arg: str | None, plat: str, info: dict, log=print) -> tuple[dict, str]:
    """The channel's own config (matched by platform + channel), else the main one."""
    if arg:
        return load_config(arg), arg
    want = {info["channel"].lower(), info.get("channel_id", "").lower()} - {""}
    paths = [ROOT / "config.toml", *sorted((ROOT / "channels").glob("*/config.toml"))]
    for p in paths:
        cfg = load_config(p)
        if platform(cfg) != plat:
            continue
        names = {channel_name(cfg), str(cfg["stream"]["channel"]).strip().lower()}
        if names & want:
            return cfg, str(p)
    cfg = load_config(ROOT / "config.toml")
    log(f"WARNING: no config for {plat} channel '{info['channel']}'. Using config.toml's settings, "
        f"with clips in 'vod clips\\{info['channel']}'. For the right webcam box, hashtags and "
        f"reaction words, copy a folder in channels\\ and set platform + channel.")
    cfg["stream"]["platform"] = plat
    cfg["stream"]["channel"] = info["channel"] if plat == "twitch" else (
        info.get("channel_id") if not info["channel"] or info["channel"].startswith("uc") else "@" + info["channel"])
    cfg["paths"]["clips_dir"] = ROOT / "vod clips" / info["channel"]
    (cfg["paths"]["clips_dir"] / "maybe").mkdir(parents=True, exist_ok=True)
    sh = cfg.setdefault("shorts", {})
    sh.update({"display_name": info["display_name"], "title_name": info["display_name"],
               "mention": info["display_name"], "hashtags": "#fyp"})
    return cfg, str(ROOT / "config.toml")


# ------------------------------------------------------------------- chat ----
def load_chat(cfg, plat: str, info: dict, tag: str, log) -> list[dict]:
    """The whole chat replay as chat.jsonl records, ts = stream start + video offset.
    Saved in vod/<tag>.chat.jsonl; a finished download is reused next time."""
    vdir = ROOT / "vod"
    vdir.mkdir(exist_ok=True)
    path, done = vdir / f"{tag}.chat.jsonl", vdir / f"{tag}.chat.done"
    if path.exists() and done.exists():
        msgs = read_jsonl(path)
        log.info("chat replay already downloaded: %d messages (%s)", len(msgs), path.name)
        return msgs
    path.unlink(missing_ok=True)
    base_ms = int(info["start"] * 1000)
    last = {"t": 0.0}

    def progress(off_ms):
        if time.time() - last["t"] > 20:
            last["t"] = time.time()
            log.info("downloading chat replay… %s of %s", hms(off_ms / 1000), hms(info["duration"]))

    if plat == "twitch":
        import twitch_vod
        source = twitch_vod.chat_messages(info["id"], progress, info["duration"])
    else:
        import youtube_chat
        source = youtube_chat.replay_messages(info["id"], progress)
    n = 0
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for off, rec in source:
            rec.pop("id", None)
            rec["ts"] = base_ms + off
            rec["off"] = off
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    done.write_text(str(n), encoding="utf-8")
    log.info("chat replay downloaded: %d messages -> vod\\%s", n, path.name)
    return read_jsonl(path)


def chat_moments(cfg, msgs: list[dict]) -> list[dict]:
    from detector import Detector
    det = Detector(cfg)
    for m in sorted(msgs, key=lambda m: m["ts"]):
        det.close_until(m["ts"])
        det.add(m)
    det.flush()
    for m in det.moments:
        m["source"] = "chat"
    return det.moments


LOOSE = {"percentile": 75, "multiplier": 1.2, "min_reactors": 2, "start_hot_bins": 1}


def chat_moments_at_least(cfg, msgs: list[dict], want: int, log) -> list[dict]:
    """Normal rules first. A stream is already over and we only keep the best `want`, so if
    its chat was too quiet for the live rules, loosen them to find its relative highlights."""
    import copy
    moments = chat_moments(cfg, msgs)
    if len(moments) >= want or not msgs:
        return moments
    loose = copy.deepcopy(cfg)
    for k, v in LOOSE.items():
        loose["detect"][k] = min(loose["detect"][k], v)
    loose["limits"]["max_clips_per_hour"] = max(loose["limits"]["max_clips_per_hour"], 60)
    extra = [m for m in chat_moments(loose, msgs)
             if all(abs(m["peak_ms"] - k["peak_ms"]) > 60_000 for k in moments)]
    for m in extra:
        m["loosened"] = True
        m["final_score"] = round(m["final_score"] * 0.5, 1)    # always rank below normal finds
    log.info("chat was quiet: %d moments with the normal rules, %d more with looser ones",
             len(moments), len(extra))
    return moments + extra


# ----------------------------------------------------------- viewer clips ----
MIN_ADD_STRENGTH = 0.5      # a lone clip needs >= 1/6 of the stream's top clip views to add a moment


def clip_strength(g: dict, top_views: int) -> float:
    """How strongly viewers backed a moment, 0..~6: up to +3 for views compared with this
    stream's most-viewed clip (so it works for big and small channels alike), and +1 for each
    extra clip of it, counted fully only once those clips got >= 10% of the top clip's views.
    Clips nobody watched add ~0: anyone can press the clip button."""
    top = max(1, top_views)
    return 3 * g["views"] / top + (g["count"] - 1) * min(1.0, g["views"] / (0.1 * top))


def apply_viewer_clips(cfg, moments: list[dict], groups: list[dict], info: dict, log) -> list[dict]:
    """Twitch viewers clipped these moments themselves: a strong sign a moment is worth
    posting. Chat moments viewers also clipped rank higher (x1.25, up to x4 for the stream's
    most-clipped, most-viewed moment). Moments chat missed are added if viewers backed them
    clearly enough, ranked against the 3rd-best chat moment (equal to it at strength 3)."""
    if not groups:
        return moments
    base, delay = info["start"], cfg["stream"]["stream_delay"]
    top_views = max(g["views"] for g in groups)
    by_score = sorted((m["final_score"] for m in moments), reverse=True)
    ref = by_score[min(2, len(by_score) - 1)] if by_score else 100.0
    # each group of viewer clips belongs to ONE chat moment: of those whose video window
    # (+-5 s) it overlaps, the one whose reaction peak is closest
    owner: dict[int, list[int]] = {}
    for i, g in enumerate(groups):
        best, best_d = None, None
        for j, m in enumerate(moments):
            a = m["start_ms"] / 1000 - delay - base - 5
            b = m["end_ms"] / 1000 - delay - base + 5
            if g["start"] < b and g["end"] > a:
                d = abs((m["peak_ms"] / 1000 - delay - base) - (g["start"] + g["end"]) / 2)
                if best_d is None or d < best_d:
                    best, best_d = j, d
        if best is not None:
            owner.setdefault(best, []).append(i)
    used = {i for hits in owner.values() for i in hits}
    for j, hits in owner.items():
        m = moments[j]
        s = sum(clip_strength(groups[i], top_views) for i in hits)
        m["viewer_clips"] = sum(groups[i]["count"] for i in hits)
        m["viewer_clip_views"] = sum(groups[i]["views"] for i in hits)
        # never below what the viewers' clips alone would score (chat may have barely reacted)
        m["final_score"] = round(max(m["final_score"] * min(4.0, 1.25 + 0.5 * s),
                                     ref * min(1.0, s / 3)), 1)
    added = []
    for i, g in enumerate(groups):
        s = clip_strength(g, top_views)
        if i in used or s < MIN_ADD_STRENGTH:
            continue
        mid = g["end"] - 5                               # clips usually end just after the moment
        added.append({
            "id": f"vc{int(g['start'])}", "start_ms": int((base + g["start"] + delay) * 1000),
            "end_ms": int((base + g["end"] + delay) * 1000), "peak_ms": int((base + mid + delay) * 1000),
            "peak_score": round(s, 2), "hot_seconds": round(g["end"] - g["start"]), "intensity": 3.0,
            "pre_seconds": 3, "max_seconds": min(60, g["end"] - g["start"] + 8),
            "unique_reactors": 0, "unique_chatters_10m": 0,
            "final_score": round(ref * min(1.0, s / 3), 1), "dominant": "hype", "groups": {},
            "top_messages": [], "source": "viewer_clips", "viewer_clips": g["count"],
            "viewer_clip_views": g["views"],
            # clip titles default to the stream's title: that says nothing about the moment
            "viewer_clip_title": "" if g["title"].strip() == info.get("title", "").strip() else g["title"]})
    log.info("viewer clips: viewers clipped %d moments; %d overlap chat moments, %d added, "
             "%d too weak (one clip, few views)", len(groups), len(used), len(added),
             len(groups) - len(used) - len(added))
    return moments + added


# ---------------------------------------------------------- most replayed ----
def heat_at(info: dict, t: float) -> float:
    for h in info.get("heatmap", []):
        if h.get("start_time", 0) <= t < h.get("end_time", 0):
            return float(h.get("value", 0))
    return 0.0


def heatmap_moments(cfg, info: dict, min_value: float = 0.5) -> list[dict]:
    """YouTube's "Most replayed" peaks as moments (strongest first)."""
    hm = info.get("heatmap") or []
    base = info["start"]
    delay = cfg["stream"]["stream_delay"]
    out = []
    for i, h in enumerate(hm):
        v = float(h.get("value", 0))
        prev = float(hm[i - 1]["value"]) if i else -1
        nxt = float(hm[i + 1]["value"]) if i + 1 < len(hm) else -1
        if v < min_value or v < prev or v < nxt or i == 0:      # skip the intro spike at 0:00
            continue
        mid = (h["start_time"] + h["end_time"]) / 2
        t = base + mid + delay                    # "chat time", like detector moments
        out.append({"id": f"heat{int(mid)}", "start_ms": int((t - 8) * 1000), "end_ms": int((t + 8) * 1000),
                    "peak_ms": int(t * 1000), "peak_score": round(v, 2), "hot_seconds": 20,  # ~20-40 s clip
                    "intensity": round(3 + 3 * v, 2), "unique_reactors": 0, "unique_chatters_10m": 0,
                    "final_score": round(100 * v, 1), "dominant": "hype", "groups": {},
                    "top_messages": [], "source": "heatmap", "replayed": round(v, 2)})
    return sorted(out, key=lambda m: m["final_score"], reverse=True)


# ---------------------------------------------------- laugh/scream + screen ----
def check_events(cfg, plat: str, info: dict, moments: list[dict], how_many: int, log) -> list[dict]:
    """Look at the best `how_many` candidates in a small (~480p) copy of just their stretch of
    video: real laughing/screaming and on-screen game events rank a moment higher (up to x2),
    music most of the way through ranks it lower (x0.5: it gets shorts muted/taken down)."""
    import events
    snd, scr, notes = events.what_works(cfg)
    for n in notes:
        log.info(n)
    if not (snd or scr) or not moments:
        return moments
    try:
        inputs = media_inputs(cfg, plat, info, None, log, low=True)
    except RuntimeError as e:
        log.info("sound/screen check skipped: %s", e)
        return moments
    vid, aud = inputs[0], inputs[1] if len(inputs) > 1 else None
    base = info["start"]
    t_start = time.time()
    cands = moments[:how_many]
    log.info("checking the top %d candidates for laughing/screaming%s…", len(cands),
             " and on-screen events" if scr else "")
    for m in cands:
        (a, b), = cutter.plan_ranges(cfg, m)[:1]
        a0, b0 = max(0.0, a - base), b - base
        try:
            sound, evs = events.analyze_span(
                cfg, vid["url"], a0, b0 - a0, input_args(vid),
                aud["url"] if aud else None, input_args(aud) if aud else None, use=(snd, scr))
        except Exception as e:  # noqa: BLE001 — one candidate failing mustn't stop the run
            log.info("  %s: couldn't check (%s: %s)", hms(a0), type(e).__name__, str(e)[-200:])
            continue
        s = events.window_summary(cfg, sound, evs)
        m["event_strength"] = s["strength"]
        m["music_share"] = s["music_share"]
        m["event_summary"] = events.describe({"laugh": s["laugh"], "scream": s["scream"],
                                              "events": s["events"], "music_share": s["music_share"]})
        m["events"] = [{k: e[k] for k in ("kind", "what", "weight")} for e in s["events"]]
        m["final_score"] = round(m["final_score"] * (1 + 0.25 * min(4.0, s["strength"])), 1)
        if s["music_share"] >= 0.5:
            m["final_score"] = round(m["final_score"] * 0.5, 1)
    log.info("checked in %.0fs", time.time() - t_start)
    return sorted(moments, key=lambda m: m["final_score"], reverse=True)


def event_moment(cfg, info: dict, r: dict) -> dict:
    """An EventDetector run (times = seconds into the video) as a moment."""
    import events
    base, delay = info["start"], cfg["stream"]["stream_delay"]
    c = lambda x: int((base + x + delay) * 1000)   # noqa: E731  video second -> "chat time"
    return {"id": f"ev{int(r['start'])}", "start_ms": c(r["start"]), "end_ms": c(r["end"]),
            "peak_ms": c(r["peak_t"]), "peak_score": round(r["peak"], 2),
            "hot_seconds": r["laugh"] + r["scream"] + 5 * len(r["events"]),
            "intensity": round(3 + min(3.0, r["score"] / 30), 2), "pre_seconds": 6,
            "unique_reactors": 0, "unique_chatters_10m": 0, "final_score": r["score"],
            "dominant": r["dominant"], "groups": {"laugh": r["laugh"], "scream": r["scream"],
                                                  "game": len(r["events"])},
            "events": [{k: e[k] for k in ("kind", "what", "weight")} for e in r["events"]],
            "event_summary": events.describe(r), "music_share": r["music_share"],
            "top_messages": [], "source": "events"}


# --------------------------------------------------- no chat: by its sound ----
def loud_peaks(db: list[float], gap: int = 45) -> list[tuple[int, float]]:
    """(second, dB above what's normal around it) of the loudest spots, best first, `gap` s apart."""
    import numpy as np
    x = np.asarray(db, dtype=float)
    if len(x) < 5:
        return []
    smooth = np.convolve(x, np.ones(3) / 3, mode="same")
    over = np.array([smooth[i] - np.median(x[max(0, i - 120): i + 121]) for i in range(len(x))])
    out = []
    for i in np.argsort(-over):
        if over[i] <= 0:
            break
        if all(abs(int(i) - t) >= gap for t, _ in out):
            out.append((int(i), float(over[i])))
    return out


def sound_moments(cfg, plat: str, info: dict, want: int, log, block: float = 300) -> list[dict]:
    """For videos without chat: listens to the whole thing (sound only, nothing is saved) for
    laughing/screaming, and fills up to `want` with its loudest spots."""
    from concurrent.futures import ThreadPoolExecutor

    import numpy as np

    import events
    import sound_events
    base, delay, total = info["start"], cfg["stream"]["stream_delay"], info["duration"] or 0
    c = lambda t: int((base + t + delay) * 1000)   # noqa: E731  video second -> "chat time"

    def plain(t, a, b, score, **more):
        return {"id": f"snd{int(t)}", "start_ms": c(a), "end_ms": c(b), "peak_ms": c(t), "peak_score": round(score, 2),
                "hot_seconds": 20, "intensity": 3.5, "unique_reactors": 0, "unique_chatters_10m": 0,
                "final_score": round(score, 1), "dominant": "loud", "groups": {}, "top_messages": [],
                "source": "sound", **more}
    if total <= 45:                                  # too short to pick from: take all of it
        return [plain(total / 2, 0, total, 50.0, pre_seconds=0, max_seconds=max(3, total))]
    src = media_inputs(cfg, plat, info, None, log, low=True)[-1]
    tagger = None if sound_events.available(cfg) else sound_events.tagger(cfg)
    runs, db = [], []
    det = events.EventDetector(cfg, runs.append)
    starts = [i * block for i in range(int(np.ceil(total / block)))]

    def load(t):
        for attempt in (0, 1):
            try:
                return sound_events.load_audio(cfg["tools"]["ffmpeg"], src["url"], t, min(block, total - t), input_args(src))
            except (RuntimeError, subprocess.SubprocessError):
                if attempt:
                    raise
    with ThreadPoolExecutor(3) as pool:              # a few parts at once: downloading is the slow bit
        for t, job in zip(starts, [pool.submit(load, t) for t in starts]):
            n = int(min(block, total - t))
            log.info("listening for the best moments: %s of %s", hms(t), hms(total))
            try:
                wave = job.result()
            except (RuntimeError, subprocess.SubprocessError) as e:
                log.info("couldn't listen to the part at %s: %s", hms(t), str(e)[-200:])
                db += [-60.0] * n
                continue
            for s in range(n):
                part = wave[s * sound_events.SR:(s + 1) * sound_events.SR]
                db.append(20 * float(np.log10(max(1e-3, np.sqrt(np.mean(part ** 2))))) if len(part) else -60.0)
            if tagger:
                events.run_detector(cfg, tagger.per_second(wave), [], t, det, seconds=n)
    det.flush()
    out = [event_moment(cfg, info, r) for r in runs]
    found = len(out)
    floor = min((m["final_score"] for m in out), default=20.0)
    for t, over in loud_peaks(db):
        if len(out) >= max(want, found):
            break
        if all(abs(c(t) - m["peak_ms"]) > 45_000 for m in out):     # always ranked below real laughs and screams
            out.append(plain(t, max(0, t - 8), t + 8, floor * min(0.9, over / 20)))
    log.info("by sound: %d moments found (%d with laughing or screaming)", len(out), found)
    return out


def scan_events(cfg, analysis: Path, info: dict, log, block: float = 600) -> list[dict]:
    """--mode video: laughing/screaming + on-screen events over the WHOLE low-res copy,
    10 minutes at a time (the screen part is slow on long streams: ~0.1 s per changed second)."""
    import events
    import screen_events
    snd, scr, notes = events.what_works(cfg)
    for n in notes:
        log.info(n)
    if not (snd or scr):
        return []
    runs = []
    det = events.EventDetector(cfg, runs.append)
    watcher = screen_events.ScreenWatcher(cfg) if scr else None
    total = info["duration"] or 0
    t = 0.0
    while t < total:
        dur = min(block, total - t)
        log.info("laugh/scream%s scan: %s of %s", " + screen" if scr else "", hms(t), hms(total))
        try:
            sound, evs = events.analyze_span(cfg, str(analysis), t, dur, watcher=watcher, use=(snd, scr))
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            log.info("scan failed at %s: %s", hms(t), e)
            break
        events.run_detector(cfg, sound, evs, t, det, seconds=int(dur))
        t += dur
    det.flush()
    out = [event_moment(cfg, info, r) for r in runs]
    log.info("laugh/scream/screen scan: %d moments", len(out))
    return out


# ------------------------------------------------------------ video (av) ----
def video_moments(cfg, analysis: Path, info: dict, log) -> list[dict]:
    """Webcam action + loudness in a low-res copy of the WHOLE stream (from 0:00)."""
    import av as avmod
    if "av" not in cfg:
        sys.exit("--mode video needs an [av] section (cam_box etc.) in the channel's config")
    log.info("analysing %s (webcam action + loudness)…", analysis.name)
    secs = avmod.measure_chunk(cfg, analysis)
    runs = []
    det = avmod.AVDetector(cfg, runs.append)
    for s, m, db in secs:
        det.feed(float(s), m, db)
    det.flush()
    base, delay = info["start"], cfg["stream"]["stream_delay"]
    pre = cfg["av"].get("pre_seconds", 8)
    out = []
    for r in runs:
        worth = r["peak"] * r["hot"]
        c = lambda t: int((base + t + delay) * 1000)   # noqa: E731  video second -> "chat time"
        out.append({"id": f"av{int(r['start'])}", "start_ms": c(r["start"]), "end_ms": c(r["last"] + 1),
                    "peak_ms": c(r["peak_t"]), "peak_score": round(r["peak"], 2), "hot_seconds": r["hot"],
                    "intensity": round(r["peak"] * 3, 2), "pre_seconds": pre, "unique_reactors": 0,
                    "unique_chatters_10m": 0, "final_score": round(worth * 10, 1),
                    "dominant": "cam" if r["motion"] >= r["loud"] else "loud",
                    "groups": {"motion": r["motion"], "loud": r["loud"]}, "top_messages": [],
                    "source": "video"})
    log.info("%d seconds analysed, %d moments found", len(secs), len(out))
    return out


# --------------------------------------------------------------- download ----
LOW_TWITCH = "480p,480p30,360p,360p30,worst"
LOW_YT = "bv*[height<=480]+ba/b[height<=480]/worst"


def media_inputs(cfg, plat: str, info: dict, quality: str | None, log, low: bool = False) -> list[dict]:
    """Direct stream URLs (+ headers) ffmpeg can seek in, so only the clip is downloaded.
    low=True: a small (~480p) copy, enough to check sounds and on-screen text."""
    errors = []
    if low:
        quality = LOW_TWITCH if plat == "twitch" else LOW_YT
    if plat == "twitch":
        q = quality or "1080p60,1080p,best"
        try:
            r = subprocess.run([cfg["tools"]["streamlink"], "--stream-url", info["url"], q],
                               capture_output=True, text=True, timeout=120)
            url = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
            if r.returncode == 0 and url.startswith("http"):
                return [{"url": url, "headers": {}}]
            errors.append(f"streamlink: {(r.stderr or r.stdout).strip()[-300:]}")
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(f"streamlink: {e}")
    ytdlp = yt_dlp_cmd(cfg)
    if ytdlp:
        if low:
            fmt = LOW_YT if plat == "youtube" else "best[height<=480]/worst"
        else:
            fmt = quality if (plat == "youtube" and quality) else (YT_FORMAT if plat == "youtube" else "best")
        r = subprocess.run([*ytdlp, "-J", "--no-warnings", "--no-playlist", "-f", fmt, info["url"]],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        if r.returncode == 0:
            j = json.loads(r.stdout)
            fmts = j.get("requested_formats") or [j]
            out = [{"url": f["url"], "headers": f.get("http_headers") or {}} for f in fmts if f.get("url")]
            if out:
                return out
        errors.append(f"yt-dlp: {r.stderr.strip()[-300:]}")
    else:
        errors.append("yt-dlp is not installed (pip install yt-dlp)")
    raise RuntimeError("couldn't get the video stream: " + " | ".join(errors))


def input_args(inp: dict) -> list[str]:
    """ffmpeg options to put before -i for one online input (headers, reconnects)."""
    out = []
    if inp["url"].startswith("http"):
        out += ["-rw_timeout", "30000000"]           # a stalled connection fails after 30 s, never hangs
    h = dict(inp["headers"])
    ua = h.pop("User-Agent", None)
    if ua:
        out += ["-user_agent", ua]
    if h:
        out += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in h.items())]
    if inp["url"].startswith("http") and ".m3u8" not in inp["url"]:
        out += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
    return out


def cut_direct(cfg, inputs: list[dict], start: float, dur: float, out: Path, log):
    """Frame-accurate cut straight from the online video (ffmpeg seeks; nothing else downloads)."""
    cmd = [cfg["tools"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y"]
    for inp in inputs:
        cmd += [*input_args(inp), "-ss", f"{max(0.0, start):.3f}", "-i", inp["url"]]
    amap = ["-map", "1:a:0"] if len(inputs) > 1 else ["-map", "0:a:0?"]
    c = cfg["clip"]
    cmd += ["-t", f"{dur:.3f}", "-map", "0:v:0", *amap, *video_codec_args(cfg), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", c["audio_bitrate"], "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    if r.returncode != 0 or not out.exists() or out.stat().st_size < 10_000:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg: {r.stderr.strip()[-400:]}")


def cut_ytdlp(cfg, plat: str, info: dict, quality: str | None, start: float, dur: float, out: Path, log):
    """Backup: let yt-dlp download just this section (re-encoded at the cut points)."""
    ytdlp = yt_dlp_cmd(cfg)
    if not ytdlp:
        raise RuntimeError("yt-dlp is not installed (pip install yt-dlp)")
    fmt = quality or (YT_FORMAT if plat == "youtube" else "best")
    tmp = out.with_name(out.stem + ".dl")
    cmd = [*ytdlp, "--no-warnings", "--no-playlist", "-f", fmt, "--download-sections",
           f"*{start:.2f}-{start + dur:.2f}", "--force-keyframes-at-cuts", "--merge-output-format", "mp4",
           "-o", str(tmp) + ".%(ext)s", info["url"]]
    ff = cfg["tools"]["ffmpeg"]
    if "/" in ff or "\\" in ff:                     # a specific ffmpeg.exe, not just "ffmpeg" on PATH
        cmd[len(ytdlp):len(ytdlp)] = ["--ffmpeg-location", ff]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
    got = next(iter(sorted(out.parent.glob(tmp.name + ".*"))), None)
    if r.returncode != 0 or not got:
        raise RuntimeError(f"yt-dlp: {r.stderr.strip()[-400:]}")
    shutil.move(str(got), out)


# ------------------------------------------------------------------- main ----
AUTO_MIN = 3


def top_arg(s: str) -> int:
    """--top: a number, or "auto" (0)."""
    return 0 if s.strip().lower() == "auto" else max(1, int(s))


def auto_cap(duration: float) -> int:
    """--top auto: at most this many clips, by how long the video is (5 to 20)."""
    return max(5, min(20, round(4 * (duration or 0) / 3600) + 2))


def auto_pick(moments: list[dict], cap: int) -> list[dict]:
    """--top auto: every clearly good moment, but at least AUTO_MIN if there are that many.
    `moments` come best first."""
    if not moments:
        return []
    bar = moments[0]["final_score"] * 0.1
    good = [m for m in moments if not m.get("loosened") and m["final_score"] >= bar]
    return good[:cap] if len(good) >= AUTO_MIN else moments[:AUTO_MIN]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("link", nargs="?", help="Twitch VOD or YouTube video link (or id)")
    ap.add_argument("--vod", help="same as link (older name)")
    ap.add_argument("--config", help="channel config (default: the one matching the stream's channel)")
    ap.add_argument("--top", type=top_arg, default=12, help='how many moments to clip (default 12), or "auto"')
    ap.add_argument("--mode", choices=("chat", "video"), default="chat")
    ap.add_argument("--analysis", help="--mode video: low-res copy of the whole stream")
    ap.add_argument("--quality", help="Twitch: streamlink quality (default 1080p60). YouTube: yt-dlp format")
    ap.add_argument("--no-heatmap", action="store_true", help="YouTube: ignore the Most replayed graph")
    ap.add_argument("--no-viewer-clips", action="store_true", help="Twitch: ignore clips viewers made")
    ap.add_argument("--no-events", action="store_true",
                    help="don't check candidates for laughing/screaming and on-screen game events")
    ap.add_argument("--no-shorts", action="store_true", help="only make clips, no vertical shorts")
    ap.add_argument("--dry-run", action="store_true", help="list the moments, download no video")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    target = args.link or args.vod
    if not target:
        ap.error("give a Twitch VOD or YouTube video link")
    plat, vid = identify(target)

    # ---- what stream is this?
    if plat == "twitch":
        import twitch_vod
        try:
            info = twitch_vod.vod_info(vid)
        except twitch_vod.VodError as e:
            sys.exit(str(e))
    else:
        main_cfg = load_config(ROOT / "config.toml")
        ytdlp = yt_dlp_cmd(main_cfg)
        if not ytdlp:
            sys.exit("YouTube needs yt-dlp. Install it with:  python -m pip install -U yt-dlp")
        info = yt_info(ytdlp, vid)
    cfg, cfg_path = pick_config(args.config, plat, info)
    log = setup_logging("vod", cfg)
    tag = ("tw" if plat == "twitch" else "yt") + vid
    log.info("%s stream: %s — %s (%s long, %s)", plat, info["display_name"], info["title"][:80],
             hms(info["duration"]), time.strftime("%Y-%m-%d", time.gmtime(info["start"])))
    log.info("settings from %s", Path(cfg_path).relative_to(ROOT) if ROOT in Path(cfg_path).parents else cfg_path)

    # ---- find moments
    auto = not args.top
    if auto:
        args.top = auto_cap(info["duration"])
    want = AUTO_MIN if auto else args.top
    by_sound = False
    if args.mode == "video":
        if not args.analysis:
            sys.exit("--mode video needs --analysis <low-res copy of the stream>")
        moments = video_moments(cfg, Path(args.analysis).resolve(), info, log) if "av" in cfg else []
        if not args.no_events:
            ev = scan_events(cfg, Path(args.analysis).resolve(), info, log)
            moments += [e for e in ev if all(abs(e["peak_ms"] - m["peak_ms"]) > 30_000 for m in moments)]
        if not moments and "av" not in cfg:
            sys.exit("--mode video found nothing: add an [av] section (cam_box) or install the "
                     "laugh/scream + screen packages (see README)")
    else:
        try:
            msgs = load_chat(cfg, plat, info, tag, log)
        except Exception as e:  # noqa: BLE001 — no chat is normal for uploads: use the sound
            log.info("no chat to read (%s)", e)
            msgs = []
        moments = chat_moments_at_least(cfg, msgs, want, log)
        log.info("chat: %d moments found in %d messages", len(moments), len(msgs))
        if not moments:
            by_sound = True
            try:
                moments = sound_moments(cfg, plat, info, args.top, log)
            except Exception as e:  # noqa: BLE001 — "most replayed" / viewers' clips may still find some
                log.info("couldn't search by sound: %s", e)
    if plat == "twitch" and not args.no_viewer_clips:
        import twitch_vod
        try:
            groups = twitch_vod.group_clips(twitch_vod.viewer_clips(info["id"], info["channel"]))
            moments = apply_viewer_clips(cfg, moments, groups, info, log)
        except Exception as e:  # noqa: BLE001 — a bonus signal; carry on without it
            log.info("viewer clips skipped: %s", e)
    hm_on = plat == "youtube" and info.get("heatmap") and not args.no_heatmap
    if hm_on:
        base, delay = info["start"], cfg["stream"]["stream_delay"]
        for m in moments:                      # people rewatched it -> ranks higher
            v = heat_at(info, m["peak_ms"] / 1000 - delay - base)
            if v:
                m["replayed"] = round(v, 2)
                m["final_score"] = round(m["final_score"] * (1 + v), 1)
    moments.sort(key=lambda m: m["final_score"], reverse=True)
    if args.mode == "chat" and not by_sound and not args.no_events and cfg.get("events", {}).get("check_ended_streams", True):
        moments = check_events(cfg, plat, info, moments, 2 * args.top, log)
    chosen = auto_pick(moments, args.top) if auto else moments[:args.top]
    if hm_on and by_sound:           # no chat: what people rewatched is the best sign there is
        hot = []
        for h in heatmap_moments(cfg, info) if info["duration"] > 45 else []:   # shorter: one clip, all of it
            if len(hot) < max(want, args.top // 2) and all(abs(h["peak_ms"] - k["peak_ms"]) > 45_000 for k in hot):
                hot.append(h)
        rest = [m for m in chosen if all(abs(m["peak_ms"] - h["peak_ms"]) > 45_000 for h in hot)]
        chosen = (hot + rest)[:args.top]
    elif hm_on and len(chosen) < want:
        taken = [m["peak_ms"] for m in chosen]
        for h in heatmap_moments(cfg, info):
            if len(chosen) >= want:
                break
            if all(abs(h["peak_ms"] - t) > 60_000 for t in taken):
                chosen.append(h)
                taken.append(h["peak_ms"])
        log.info("most-replayed graph added %d moments", sum(m["source"] == "heatmap" for m in chosen))
    if not chosen:
        log.info("no moments found. Try lower [detect] settings for this channel "
                 "(python replay.py vod\\%s.chat.jsonl shows what to change)", tag)
        return

    # ---- plan each clip in stream time
    base = info["start"]
    plans = []
    for m in chosen:
        (a, b), = cutter.plan_ranges(cfg, m)[:1]
        a0, b0 = max(0.0, a - base), min(info["duration"] or 1e9, b - base)
        if b0 - a0 < 3:
            continue
        plans.append((m, a0, b0))
    log.info("clipping the top %d moments:", len(plans))
    for i, (m, a0, b0) in enumerate(plans, 1):
        top = " | ".join(f"{t['text']} x{t['count']}" for t in m.get("top_messages", [])[:3])
        if m.get("source") == "viewer_clips":
            top = "(chat missed it) viewer clip: " + (f"\"{m['viewer_clip_title'][:40]}\""
                                                      if m["viewer_clip_title"] else "(untitled)")
        tags = ""
        if m.get("viewer_clips"):
            tags += f"  [viewers clipped {m['viewer_clips']}x, {m['viewer_clip_views']} views]"
        if m.get("replayed"):
            tags += f"  [replayed {m['replayed']:.0%}]"
        if m.get("event_summary"):
            tags += f"  [{m['event_summary']}]"
        log.info("  %2d. %s-%s (%2ds) score %-7s %-8s %s%s", i, hms(a0), hms(b0), b0 - a0, m["final_score"],
                 m["dominant"], top, tags)
    if args.dry_run:
        log.info("dry run: nothing downloaded")
        return

    # ---- download, cut, caption, short
    cdir = cfg["paths"]["clips_dir"]
    work = cdir / ".work"
    work.mkdir(parents=True, exist_ok=True)
    sh = cfg.get("shorts", {})
    make_short = not args.no_shorts and sh.get("enabled", True) and "cam_box" in sh
    out_dir = ms.OUT_ROOT / ms.safe_filename(sh.get("display_name", info["display_name"]))
    if make_short:
        out_dir.mkdir(parents=True, exist_ok=True)
    elif not args.no_shorts:
        log.info("no [shorts] cam_box for this channel: making clips only")
    inputs = None
    made = 0
    for n, (m, a0, b0) in enumerate(plans, 1):
        name = f"{tag}-{hms(a0).replace(':', '')}"
        if (cdir / f"{name}.json").exists() or (cdir / "maybe" / f"{name}.json").exists():
            log.info("[%d/%d] %s already made", n, len(plans), name)
            continue
        for leftover in cdir.glob(f"{name}*"):        # half-finished from an interrupted run: redo
            if leftover.is_file():
                leftover.unlink(missing_ok=True)
        log.info("[%d/%d] %s  %s-%s (%ds)", n, len(plans), name, hms(a0), hms(b0), b0 - a0)
        clip = cdir / f"{name}.mp4"
        tmp = work / f"{name}.mp4"
        ok = False
        for attempt in range(2):                     # stream links expire: refresh once
            try:
                if inputs is None:
                    inputs = media_inputs(cfg, plat, info, args.quality, log)
                cut_direct(cfg, inputs, a0, b0 - a0, tmp, log)
                ok = True
                break
            except RuntimeError as e:
                log.info("direct cut failed (%s)%s", str(e)[-300:], "; retrying" if attempt == 0 else "")
                inputs = None
        if not ok:
            try:
                cut_ytdlp(cfg, plat, info, args.quality, a0, b0 - a0, tmp, log)
                ok = True
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                log.info("download failed: %s", str(e)[-500:])
        if not ok:
            continue
        shutil.move(str(tmp), clip)
        files = {"clip": clip.name}
        c = cfg["clip"]
        srt = cutter.make_captions(cfg, log, clip) if c["captions"] else None
        if srt:
            files["srt"] = srt.name
        if srt or c.get("cam_enlarge"):
            files["captioned"] = cutter.render(cfg, log, clip, srt, vertical=False).name
        if c.get("vertical"):
            files["vertical"] = cutter.render(cfg, log, clip, srt, vertical=True).name
        meta = dict(m)
        meta.update({
            "name": name, "files": files, "duration": round(b0 - a0, 2),
            "video_ranges": [[round(base + a0, 3), round(base + b0, 3)]],
            "channel": channel_name(cfg), "channel_url": channel_url(cfg), "platform": plat,
            "stream_date": time.strftime("%Y-%m-%d", time.gmtime(base)), "stream_id": f"vod-{tag}",
            "session": f"vod-{tag}", "vod": info["url"], "vod_time": hms(a0),
        })
        link = info["url"] + (f"?t={int(a0)}s" if plat == "twitch" else f"&t={int(a0)}s")
        (cdir / f"{name}.txt").write_text(f"Streamer: {channel_url(cfg)}\nStream: {link}\n"
                                          f"Stream date: {meta['stream_date']}\n", encoding="utf-8")
        short = None
        if make_short:
            with open(out_dir / ".done.txt", "a", encoding="utf-8") as f:   # don't let make_shorts redo it
                f.write(name + "\n")
            short = ms.make_one(cfg, sh, meta, out_dir, log)
        # written LAST: if the run is interrupted before this, a rerun redoes the clip
        (cdir / f"{name}.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        made += 1
        log.info("CLIP READY %s%s", clip.name, f" -> short {short.name}" if short else "")
    try:
        import report
        report.update(cfg, log)
    except Exception as e:  # noqa: BLE001 — the clips are done; the index is a bonus
        log.info("index.md not updated: %s", e)
    log.info("done: %d new clips from %s (in %s)", made, info["url"], cdir)


if __name__ == "__main__":
    main()
