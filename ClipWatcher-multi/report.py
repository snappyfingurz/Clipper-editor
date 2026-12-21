#!/usr/bin/env python3
"""report.py — rank clips, keep the best per stream, write clips/index.md.

* Keeps the top keep_top_n clips of each stream in clips/; moves the rest
  (with their captioned/vertical/srt/txt/json files) to clips/maybe/.
* Writes a credit .txt next to every clip.
* Writes clips/index.md, best first.

cutter.py calls update() after every clip; you can also run it by hand:
    python report.py
"""
from __future__ import annotations

import json
import shutil
import time
import zlib
from pathlib import Path

from common import channel_url, credit_url, load_config, setup_logging

TITLES = {
    "laugh": ["{Name} had chat crying 😂", "Chat could NOT stop laughing at this",
              "{Name} broke chat with this one 💀", "This had all of chat in tears"],
    "wow": ["Chat could not believe what {Name} just did", "{Name} pulled off the impossible?!",
            "NO WAY {Name} just did that", "The moment chat lost its mind"],
    "agitated": ["Chat was NOT ready for this", "{Name}… what just happened?!",
                 "Chat is furious right now", "This went horribly wrong for {Name}"],
    "hype": ["{Name} gets the W", "Chat went crazy for this {Name} moment",
             "LETS GO — {Name} hype moment", "Clip it! {Name}'s best moment of the stream"],
    "spicy": ["{Name} had chat down bad 🥵", "Chat was NOT ready for {Name} 😳",
              "Ayo {Name} 👀", "{Name} broke chat with this one 😳"],
    "cam": ["Watch what {Name} does here 👀", "{Name} on cam 👀", "{Name} had to do it on stream",
            "Wait for it… {Name}"],
    "loud": ["{Name} could NOT hold it in", "{Name} lost it here 😂", "This got LOUD", "{Name} reacts"],
    "lw": ["Chat had to decide: W or L?", "Chat flooded the W/L for {Name}",
           "{Name} took a HUGE W… or L?", "Chat's verdict on {Name} was instant"],
    "emote": ["Chat spammed emotes at this {Name} moment", "Chat turned into pure emotes 💀",
              "The emote wall says it all", "{Name} made chat go full emote mode"],
}


def suggest_title(m: dict) -> str:
    opts = TITLES.get(m.get("dominant"), TITLES["hype"])
    pick = opts[zlib.crc32(m["name"].encode()) % len(opts)]
    return pick.format(Name=m.get("channel", "streamer").capitalize())


def clip_files(meta: dict) -> list[str]:
    n = meta["name"]
    return list(meta.get("files", {}).values()) + [f"{n}.json", f"{n}.txt"]


def update(cfg: dict, log=None) -> Path:
    cdir = cfg["paths"]["clips_dir"]
    maybe = cdir / "maybe"
    keep_n = cfg["clip"]["keep_top_n"]
    metas = []
    for folder in (cdir, maybe):
        for f in folder.glob("*.json"):
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
                m["_dir"] = folder
                metas.append(m)
            except (OSError, json.JSONDecodeError):
                pass

    # credit line next to every clip
    for m in metas:
        txt = m["_dir"] / f"{m['name']}.txt"
        if not txt.exists():
            txt.write_text(f"Streamer: {credit_url(m)}\n"
                           f"Stream date: {m['stream_date']}\n", encoding="utf-8")

    # rank within each stream; top N stay, the rest go to maybe/
    streams: dict[str, list] = {}
    for m in metas:
        streams.setdefault(m.get("stream_id", m["stream_date"]), []).append(m)
    for sid, ms in streams.items():
        ms.sort(key=lambda m: m["final_score"], reverse=True)
        for rank, m in enumerate(ms):
            want = cdir if rank < keep_n else maybe
            if m["_dir"] != want:
                for fn in clip_files(m):
                    src = m["_dir"] / fn
                    if src.exists():
                        shutil.move(str(src), want / fn)
                if log:
                    log.info("moved %s to %s", m["name"], "clips/" if want == cdir else "clips/maybe/")
                m["_dir"] = want

    # index.md
    lines = [f"# Clips — {channel_url(cfg).split('://', 1)[-1]}", "",
             f"_Updated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}. "
             f"Best first. Top {keep_n} per stream are in this folder; the rest are in `maybe/`._", ""]
    for sid in sorted(streams, reverse=True):
        ms = streams[sid]
        lines += [f"## Stream {ms[0]['stream_date']} (session {sid})", ""]
        for i, m in enumerate(ms, 1):
            rel = "" if m["_dir"] == cdir else "maybe/"
            t = time.strftime("%H:%M:%S UTC", time.gmtime(m["start_ms"] / 1000))
            lines.append(f"### {i}. {suggest_title(m)}" + ("  _(maybe)_" if rel else ""))
            lines.append("")
            lines.append(f"- **Time:** {m['stream_date']} {t} · **Length:** {m['duration']:.0f}s · "
                         f"**Score:** {m['final_score']:.0f}")
            if m.get("vod"):
                lines.append(f"- **From the ended stream:** {m['vod']} at {m.get('vod_time', '')}")
            if m.get("viewer_clips"):
                who = "Found by viewers' clips" if m.get("source") == "viewer_clips" else "Viewers clipped it too"
                title = f" (top clip: \"{m['viewer_clip_title']}\")" if m.get("viewer_clip_title") else ""
                lines.append(f"- **{who}:** {m['viewer_clips']} clip(s), "
                             f"{m.get('viewer_clip_views', 0):,} views{title}")
            if m.get("event_summary"):
                who = "Found by sound/screen" if m.get("source") == "events" else "Sound/screen"
                lines.append(f"- **{who}:** {m['event_summary']}")
            if m.get("music_share", 0) >= 0.5:
                lines.append(f"- **Warning:** music plays through {m['music_share']:.0%} of this clip; "
                             "platforms may mute or remove it")
            if m.get("source") == "heatmap":
                lines.append(f"- **Found by YouTube's Most replayed graph:** "
                             f"{m.get('replayed', 0):.0%} of the stream's top replay level")
            elif m.get("source") in ("video", "vod"):
                g = m.get("groups", {})
                lines.append(f"- **Found by video:** {g.get('motion', 0)}s of webcam action, "
                             f"{g.get('loud', 0)}s loud audio · peak {m['peak_score']:.1f}")
            elif m.get("source") not in ("viewer_clips", "events"):       # chat moment
                lines.append(f"- **Reaction:** {m['dominant']} · peak {m['peak_score']:.0f} · "
                             f"{m['hot_seconds']:.0f}s hot · {m['unique_reactors']} of "
                             f"{m['unique_chatters_10m']} recent chatters reacted")
            top = ", ".join(f"`{x['text']}` ×{x['count']}" for x in m["top_messages"])
            if top:
                lines.append(f"- **Chat said:** {top}")
            links = []
            for label, key in (("clip", "clip"), ("captioned", "captioned"),
                               ("vertical", "vertical"), ("captions", "srt")):
                if key in m.get("files", {}):
                    links.append(f"[{label}]({rel}{m['files'][key]})")
            links.append(f"[credit]({rel}{m['name']}.txt)")
            lines.append("- **Files:** " + " · ".join(links))
            lines.append("")
    out = cdir / "index.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


if __name__ == "__main__":
    cfg = load_config()
    print(update(cfg, setup_logging("report", cfg)))
