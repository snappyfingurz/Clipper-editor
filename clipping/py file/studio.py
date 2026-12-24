"""studio.py: ClipWatcher inside the editor app.

The editor server (app.py) mounts these routes, so one window does everything:

  Watch    one box for any Twitch / YouTube link (link_info.py says what it is): a channel or live
           stream is watched (watch_all.py), a finished stream or video is clipped (vod_clips.py).
           Start / stop the clip watcher for the channels you pick, see each channel's state
           (waiting for the stream, live, error), add channels, check what's installed.
  Library  every clip the watcher cut, the short it made from it, and your own exports.
           A clip opens in the editor two ways:
             "short"  the automatic short as an editable project (its hook, title, layout, captions)
             "raw"    the raw clip as a fresh project, to edit by hand
           Either way the clip is linked (not copied) into the editor's clips folder.

ClipWatcher is found next to this folder (../../ClipWatcher-multi) or at CLIPWATCHER_DIR.
Nothing here imports ClipWatcher's modules: it runs them as their own processes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import tomllib
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

HERE = Path(__file__).resolve().parent
CW_ROOT = Path(os.environ.get("CLIPWATCHER_DIR", HERE.parent.parent / "ClipWatcher-multi")).resolve()
THUMB_DIR = Path(os.environ.get("TEMP", str(HERE))) / "clipwatch_thumbs"
NT = os.name == "nt"


class Ctx:
    """What studio needs from app.py, read when used (app.py can change its folders at start-up)."""
    dl_dir = staticmethod(lambda: HERE / "drive downloads")
    out_dir = staticmethod(lambda: HERE / "ready to upload")
    ffmpeg = staticmethod(lambda: "ffmpeg")
    safe_filename = staticmethod(lambda s: re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", s).strip(" .")[:90])


ctx = Ctx()


def cw_ok() -> bool:
    return (CW_ROOT / "watch_all.py").is_file() and (CW_ROOT / "config.toml").is_file()


# ================================================================= channels ====
def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _load_raw(path: Path, depth: int = 0) -> dict:
    """Same rules as ClipWatcher's common._load_raw: `extends = "other.toml"` inherits that file."""
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    parent = cfg.pop("extends", None)
    if parent and depth < 5:
        cfg = _merge(_load_raw(path.resolve().parent / parent, depth + 1), cfg)
    return cfg


def _plain_channel(ch: str) -> str:
    ch = str(ch).strip().rstrip("/")
    ch = ch.rsplit("/", 1)[-1] if "/" in ch else ch
    return ch.lstrip("@#").lower()


def _key(platform: str, channel: str) -> str:
    """One id per channel: the same name on Twitch and on YouTube are two channels."""
    return ("yt:" if platform == "youtube" else "") + _plain_channel(channel)


def config_files() -> list[tuple[str, Path]]:
    """(id, config.toml): 'main' is ClipWatcher's own config.toml, the rest are channels/<id>/."""
    if not cw_ok():
        return []
    out = [("main", CW_ROOT / "config.toml")]
    for p in sorted((CW_ROOT / "channels").glob("*/config.toml")):
        if not p.parent.name.startswith("_"):          # _youtube_example etc. are templates
            out.append((p.parent.name, p))
    return out


def channel_info(cid: str, path: Path) -> dict:
    try:
        cfg = _load_raw(path)
    except (OSError, tomllib.TOMLDecodeError) as e:
        return {"id": cid, "error": f"config.toml can't be read: {e}", "channel": cid, "display": cid}
    stream, sh, paths = cfg.get("stream", {}), cfg.get("shorts", {}), cfg.get("paths", {})
    raw_ch = str(stream.get("channel", cid))
    display = sh.get("display_name") or raw_ch
    plat = str(stream.get("platform", "twitch")).lower()
    clips = Path(paths.get("clips_dir", "clips"))
    clips = clips if clips.is_absolute() else path.parent / clips
    logs = Path(paths.get("logs_dir", "logs"))
    logs = logs if logs.is_absolute() else path.parent / logs
    return {
        "id": cid, "channel": raw_ch, "key": _key(plat, raw_ch), "display": display, "platform": plat,
        "enabled": stream.get("enabled", True) is not False,
        "shorts": sh.get("enabled", True) is not False and "cam_box" in sh,
        "cam_box": sh.get("cam_box"), "cam_share": sh.get("cam_share", 0.38),
        "hashtags": sh.get("hashtags", ""), "mention": sh.get("mention", ""), "game": sh.get("game", ""),
        "title_name": sh.get("title_name", display), "hook_size": sh.get("hook_size", 66),
        "caption_size": sh.get("caption_size", 54), "caption_margin": sh.get("caption_margin", 330),
        "clips_dir": clips, "logs_dir": logs, "config": path,
        "shorts_dir": CW_ROOT / "ready to upload" / ctx.safe_filename(display),
    }


def all_channels() -> list[dict]:
    return [channel_info(cid, p) for cid, p in config_files()]


def get_channel(cid: str) -> dict:
    for c, p in config_files():
        if c == cid:
            info = channel_info(c, p)
            if "error" in info:
                raise HTTPException(400, info["error"])
            return info
    raise HTTPException(404, f"No channel called {cid}")


# --- editing config.toml in place (keeps every comment and the rest of the file) ---
def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def set_toml_key(text: str, section: str, key: str, value) -> str:
    """`key = value` inside [section]: replaces the line if it's there, else adds it to the section
    (or adds the section at the end)."""
    lines = text.splitlines()
    line = f"{key} = {toml_value(value)}"
    start = next((i for i, l in enumerate(lines) if l.strip() == f"[{section}]"), None)
    if start is None:
        return text.rstrip("\n") + f"\n\n[{section}]\n{line}\n"
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
    for i in range(start + 1, end):
        m = re.match(rf"(\s*){re.escape(key)}\s*=\s*", lines[i])
        if m:
            old = lines[i]
            # keep a trailing comment, if the old value was simple enough to find where it ends
            cm = re.search(r"\s+#[^\"']*$", old) if key != "enabled" else None   # an on/off note would go stale
            lines[i] = m.group(1) + line + (cm.group(0) if cm else "")
            return "\n".join(lines) + "\n"
    last = start
    for i in range(start + 1, end):
        if lines[i].strip() and not lines[i].lstrip().startswith("#"):
            last = i
    lines.insert(last + 1, line)
    return "\n".join(lines) + "\n"


def write_config(path: Path, changes: list[tuple[str, str, object]]):
    text = path.read_text(encoding="utf-8")
    for section, key, value in changes:
        text = set_toml_key(text, section, key, value)
    tomllib.loads(text)                                   # never save a file ClipWatcher can't read
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


NEW_CHANNEL = """\
# {display} — inherits every setting from the main config.toml and only changes what's listed here.
# Clips, logs and video for this channel stay in this folder. Made by the Shorts studio app.
extends = "../../config.toml"

[stream]
platform = "{platform}"
channel = {channel}
enabled = {enabled}
{delay}
[shorts]
display_name = {folder_q}
title_name = {display_q}
game = {game}
cam_box = [0.0, 0.0, 0.25, 0.25]  # where the webcam is (left, top, width, height as shares of the frame)
hashtags = {hashtags}
mention = {display_q}

[paths]
clips_dir = "clips"
"""


def add_channel(platform: str, channel: str, display: str, game: str, hashtags: str, enabled: bool = True) -> str:
    platform = "youtube" if platform == "youtube" else "twitch"
    channel = channel.strip()
    if platform == "twitch":
        channel = _plain_channel(channel)
        if not re.fullmatch(r"[a-z0-9_]{2,25}", channel):
            raise ValueError("A Twitch channel name is 2-25 letters, numbers or _ (the part after twitch.tv/).")
    elif not channel or len(channel) > 200:
        raise ValueError("Give the YouTube channel's @handle, its UC… id or its link.")
    elif not re.match(r"@|https?://|UC[\w-]{22}$", channel):
        channel = "@" + channel
    cid = re.sub(r"[^a-z0-9_-]", "", _plain_channel(channel).lower())[:40] or "channel"
    others = all_channels()
    if any(c.get("key") == _key(platform, channel) for c in others):
        raise ValueError(f"{channel} is already in your channels.")
    folder = CW_ROOT / "channels" / cid
    n = 2
    while folder.exists():
        folder, n = CW_ROOT / "channels" / f"{cid}{n}", n + 1
    display = " ".join(display.split())[:80] or channel.lstrip("@")
    # the name is also the folder its shorts go to, so two channels can't share one
    folder_name = display
    if any(c["display"].lower() == display.lower() for c in others):
        folder_name = f"{display} ({'YouTube' if platform == 'youtube' else 'Twitch'})"
    text = NEW_CHANNEL.format(platform=platform, channel=toml_value(channel), display=display,
                              folder_q=toml_value(folder_name), display_q=toml_value(display), game=toml_value(game.strip()),
                              hashtags=toml_value(hashtags.strip() or f"#{re.sub(r'[^A-Za-z0-9]', '', display)} #fyp"),
                              enabled=toml_value(enabled),
                              delay="stream_delay = 10\n" if platform == "youtube" else "")
    tomllib.loads(text)
    folder.mkdir(parents=True)
    (folder / "config.toml").write_text(text, encoding="utf-8")
    return folder.name


# =================================================================== watcher ====
EVENT_RULES = [   # (pattern in a log line, what it means for the channel)
    (re.compile(r"WENT LIVE"), "live"),
    (re.compile(r"WENT OFFLINE|recorder started"), "waiting"),
    (re.compile(r"MISSING |CONFIG ERROR"), "error"),
]
TAGGED = re.compile(r"^\[([^\]]+?)\s*\] (.*)$")
STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\s+(\S+)\s+")


class Proc:
    """One ClipWatcher program running in the background, its output kept in memory."""

    def __init__(self, kind: str, cmd: list[str], feed, keys: list[str] | None = None, shorts: bool = False):
        self.kind, self.feed = kind, feed
        self.keys, self.shorts = keys or [], shorts        # the channels it watches; does it make the shorts too?
        self.started = time.time()
        self.ended: float | None = None
        self.code: int | None = None
        self.stopping = False
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if NT else 0   # so Stop can send Ctrl-Break to it alone
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        self.p = subprocess.Popen(cmd, cwd=str(CW_ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, env=env, text=True, encoding="utf-8",
                                  errors="replace", creationflags=flags,
                                  start_new_session=not NT)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for raw in self.p.stdout:
            self.feed(self, raw.rstrip("\r\n"))
        self.code = self.p.wait()
        self.ended = time.time()
        self.feed(self, None)

    def alive(self) -> bool:
        return self.p.poll() is None

    def stop(self):
        """Ask nicely (Ctrl-Break: every part saves what it has and closes), then force after 40 s."""
        if not self.alive() or self.stopping:
            return
        self.stopping = True
        try:
            if NT:
                self.p.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(self.p.pid, signal.SIGINT)
        except OSError:
            pass

        def force():
            try:
                self.p.wait(timeout=40)
            except subprocess.TimeoutExpired:
                if NT:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True)
                else:
                    os.killpg(self.p.pid, signal.SIGKILL)
        threading.Thread(target=force, daemon=True).start()


class Studio:
    def __init__(self):
        self.lock = threading.Lock()
        self.watchers: list[Proc] = []           # one per start: a channel can be added while others record
        self.tags: dict[str, str] = {}           # how a channel is written in the output -> its key
        self.vod: Proc | None = None
        self.vod_job: dict | None = None         # what the finished-video clipping is doing, for the page
        self.state: dict[str, dict] = {}         # channel key -> {state, msg, since, clips, shorts}
        self.make_shorts = True

    # --- output ---
    def feed(self, p: Proc, text: str | None):
        kind = p.kind
        if text is None:
            ok = p.stopping or p.code == 0
            with self.lock:
                if kind == "watch":
                    for k in p.keys:
                        if k in self.state:
                            self.state[k].update(state="off" if ok else "error", msg="" if ok else "It stopped unexpectedly. Press Start watching to try again.")
                elif self.vod_job and p is self.vod:
                    self.vod_job.update(state="stopped" if p.stopping else "done" if ok else "failed", ended=time.time())
            return
        if kind == "vod":
            self.vod_line(text)
        m = TAGGED.match(text)
        key = self.tags.get(m[1].strip().lower()) if m else None
        with self.lock:
            st = self.state.get(key)
            if not st:
                return
            for rx, new_state in EVENT_RULES:
                if rx.search(m[2]):
                    st.update(state=new_state, since=time.time(),
                              msg=STAMP.sub("", m[2])[:200] if new_state == "error" else "")
                    return
            if st["state"] == "starting" and "error" not in m[2].lower():
                st["state"] = "waiting"

    def vod_line(self, text: str):
        """Turns vod_clips.py's output into where the job is: step (reading/finding/cutting), n of total, clips made."""
        body = STAMP.sub("", text).strip()
        with self.lock:
            j = self.vod_job
            if not j or not body:
                return
            if m := re.match(r"\[(\d+)/(\d+)\] ", body):
                j.update(step="cutting", n=int(m[1]), total=int(m[2]))
                if "already made" in body:
                    j["had"] += 1
            elif body.startswith("CLIP READY"):
                j["made"] += 1
            elif m := re.search(r"(?:chat replay… |best moments: )(\d+):(\d+):(\d+) of (\d+):(\d+):(\d+)", body):
                h1, m1, s1, h2, m2, s2 = map(int, m.groups())
                j.update(step="listening" if "best moments" in body else "reading",
                         part=min(1.0, (h1 * 3600 + m1 * 60 + s1) / max(1, h2 * 3600 + m2 * 60 + s2)))
            elif body.startswith("checking the top"):
                j.update(step="checking", part=None)
            elif body.startswith("download failed"):
                j["failed"] += 1
            j["last"] = body[:300]

    # --- control ---
    def watching(self) -> list[Proc]:
        return [p for p in self.watchers if p.alive()]

    def watched_keys(self) -> list[str]:
        return [k for p in self.watching() for k in p.keys]

    def start_watch(self, keys: list[str] | None, shorts: bool) -> str:
        """Start watching the switched-on channels (or just `keys`) that aren't being watched yet."""
        if any(p.stopping for p in self.watching()):
            raise RuntimeError("The clip watcher is still stopping. Try again in a moment.")
        chans = [c for c in all_channels() if "error" not in c and c["enabled"]]
        if keys:
            chans = [c for c in chans if c["key"] in keys]
        if not chans:
            raise RuntimeError("No channels are switched on. Switch one on first.")
        busy = self.watched_keys()
        chans = [c for c in chans if c["key"] not in busy]
        if not chans:
            return "already"
        shorts_here = shorts and not any(p.shorts for p in self.watching())    # one shorts maker is enough
        names = [c["channel"] for c in chans] + (["shorts"] if shorts_here else [])
        with self.lock:
            if not busy:
                self.state = {}
            for c in chans:
                self.tags[c["channel"].strip().lower()] = c["key"]
                self.state[c["key"]] = {"state": "starting", "since": time.time(), "msg": ""}
        self.make_shorts = shorts or any(p.shorts for p in self.watching())
        self.watchers = self.watching() + [
            Proc("watch", [sys.executable, "-u", str(CW_ROOT / "watch_all.py"), *names], self.feed,
                 [c["key"] for c in chans], shorts_here)]
        return "started"

    def stop_watch(self):
        for p in self.watching():
            p.stop()

    def open_link(self, link: str, top: int, shorts: bool) -> dict:
        """Whatever was pasted: watch it if it's a channel or a live stream, clip it if it's over."""
        info = link_info(link)
        ids = {_key(info["platform"], x) for x in (info["channel"], info.get("channel_id")) if x}
        c = next((c for c in all_channels() if c.get("key") in ids), None)
        video = info["kind"] == "video"
        if video and self.vod and self.vod.alive():
            raise RuntimeError("Another video is being clipped right now. Wait for it to finish, or stop it.")
        if not c:           # its clips need a channel to live in (switched off if it's only for this one video)
            cid = add_channel(info["platform"], info["channel"], info["display"], "", "", enabled=not video)
            c = get_channel(cid)
        out = {"kind": info["kind"], "display": c["display"], "title": info.get("title", ""), "live": info["live"],
               "other_stream": bool(info.get("other_stream")), "channel": c["id"]}
        if video:
            self.start_vod(info["link"], top, shorts, c["id"], out["title"] or c["display"])
            return out
        if not c["enabled"]:
            write_config(c["config"], [("stream", "enabled", True)])
        out["already"] = self.start_watch([c["key"]], shorts) == "already"
        return out

    def start_vod(self, link: str, top: int, shorts: bool, cid: str, title: str):
        """top = how many clips, 0 = auto (as many as there are good moments)."""
        if self.vod and self.vod.alive():
            raise RuntimeError("Another video is being clipped right now. Wait for it to finish, or stop it.")
        cmd = [sys.executable, "-u", str(CW_ROOT / "vod_clips.py"), link, "--top", str(min(40, top)) if top > 0 else "auto",
               "--config", str(get_channel(cid)["config"])]
        if not shorts:
            cmd.append("--no-shorts")
        with self.lock:
            self.vod_job = {"title": title, "channel": cid, "state": "running", "step": "opening", "part": None,
                            "n": 0, "total": 0, "made": 0, "had": 0, "failed": 0, "last": "", "ended": None}
        self.vod = Proc("vod", cmd, self.feed)

    def stop_vod(self):
        if self.vod and self.vod.alive():
            self.vod.stop()

    def shutdown(self):
        running = [p for p in (*self.watchers, self.vod) if p and p.alive()]
        for p in running:
            p.stop()
        for p in running:
            if p.alive():
                try:
                    p.p.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    pass

    def snapshot(self) -> dict:
        with self.lock:
            state = {k: dict(v) for k, v in self.state.items()}
            job = dict(self.vod_job) if self.vod_job else None
        ws = self.watching()
        return {"state": state,
                "watch": {"running": bool(ws), "stopping": any(p.stopping for p in ws),
                          "started": min((p.started for p in ws), default=None)},
                "vod": self._proc_info(self.vod), "vod_job": job,
                "watch_channels": self.watched_keys(), "make_shorts": self.make_shorts}

    @staticmethod
    def _proc_info(p: Proc | None) -> dict | None:
        if not p:
            return None
        return {"running": p.alive(), "stopping": p.stopping and p.alive(), "started": p.started,
                "ended": p.ended, "code": p.code}


def link_info(link: str) -> dict:
    """Ask ClipWatcher's link_info.py what a pasted link is."""
    if not link.strip():
        raise RuntimeError("Paste a Twitch or YouTube link first.")
    if link.strip().startswith("-") or len(link) > 500:
        raise RuntimeError("That isn't a Twitch or YouTube link.")
    try:
        r = subprocess.run([sys.executable, str(CW_ROOT / "link_info.py"), link.strip()], cwd=str(CW_ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=90, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=subprocess.CREATE_NO_WINDOW if NT else 0)
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        raise RuntimeError("Twitch or YouTube took too long to answer. Try again.") from None
    except (IndexError, ValueError):
        raise RuntimeError("Couldn't read that link. Try again, or paste the channel's link.") from None
    if info.get("error"):
        raise RuntimeError(info["error"])
    return info


studio = Studio()


# ================================================================ disk stats ====
def clip_metas(c: dict) -> list[dict]:
    out = []
    for folder, maybe in ((c["clips_dir"], False), (c["clips_dir"] / "maybe", True)):
        if not folder.is_dir():
            continue
        for f in folder.glob("*.json"):
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            clip = (m.get("files") or {}).get("clip")
            if not m.get("name") or not clip or not (folder / clip).is_file():
                continue
            m["_dir"], m["_maybe"] = folder, maybe
            out.append(m)
    out.sort(key=lambda m: m.get("start_ms", 0), reverse=True)
    return out


def shorts_in(c: dict) -> list[dict]:
    """Finished shorts in ready to upload/<Streamer>/, each with the clip it came from (if known)."""
    d = c["shorts_dir"]
    if not d.is_dir():
        return []
    out = []
    for p in d.glob("*.mp4"):
        if p.name.startswith("_tmp_"):
            continue
        proj = None
        try:
            proj = json.loads(p.with_suffix(".project.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        out.append({"file": p.name, "title": p.stem, "mtime": p.stat().st_mtime, "mb": round(p.stat().st_size / 1e6, 1),
                    "clip": (proj or {}).get("clip"), "has_project": bool(proj),
                    "post": _read(p.with_suffix(".txt"))})
    out.sort(key=lambda s: s["mtime"], reverse=True)
    return out


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")[:2000]
    except OSError:
        return ""


def today_start() -> float:
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def channel_rows() -> list[dict]:
    rows = []
    t0 = today_start()
    for c in all_channels():
        if "error" in c:
            rows.append({k: c[k] for k in ("id", "channel", "display", "error")})
            continue
        metas = clip_metas(c)
        shorts = shorts_in(c)
        rows.append({
            "id": c["id"], "channel": c["channel"], "key": c["key"], "display": c["display"], "platform": c["platform"],
            "enabled": c["enabled"], "shorts_on": c["shorts"], "game": c["game"], "hashtags": c["hashtags"],
            "mention": c["mention"], "cam_box": c["cam_box"],
            "clips": len(metas), "clips_today": sum(1 for m in metas if m.get("start_ms", 0) / 1000 >= t0),
            "last_clip": metas[0].get("start_ms", 0) / 1000 if metas else None,
            "shorts": len(shorts), "shorts_today": sum(1 for s in shorts if s["mtime"] >= t0),
            "url": (f"https://twitch.tv/{_plain_channel(c['channel'])}" if c["platform"] == "twitch" else
                    c["channel"] if c["channel"].startswith("http") else f"https://www.youtube.com/@{c['channel'].lstrip('@')}"),
        })
    return rows


# =========================================================== setup checks ====
def setup_checks() -> list[dict]:
    """What ClipWatcher and the editor need, and whether this PC has it."""
    out = []

    def item(name, ok, need, fix=""):
        out.append({"name": name, "ok": bool(ok), "need": need, "fix": "" if ok else fix})

    item("ClipWatcher folder", cw_ok(), "required", f"Put the ClipWatcher-multi folder at {CW_ROOT} (or set CLIPWATCHER_DIR).")
    tools = {}
    if cw_ok():
        try:
            tools = _load_raw(CW_ROOT / "config.toml").get("tools", {})
        except Exception:
            pass

    def have(exe: str) -> bool:
        p = Path(exe)
        return bool(shutil.which(exe)) or (p.is_absolute() and p.exists()) or (CW_ROOT / exe).exists()

    item("streamlink (records live streams)", have(tools.get("streamlink", "streamlink")), "required",
         "Press Set up, or: winget install Streamlink.Streamlink")
    item("ffmpeg + ffprobe (cuts the video)", have(tools.get("ffmpeg", "ffmpeg")) and have(tools.get("ffprobe", "ffprobe")),
         "required", "Press Set up, or: winget install Gyan.FFmpeg")
    import importlib.util
    cpp = have(tools.get("whisper_cli", "tools/whisper/whisper-cli.exe")) and (CW_ROOT / tools.get(
        "whisper_model", "tools/whisper/models/ggml-small.en.bin")).exists()
    item("Whisper (captions on clips)", cpp or importlib.util.find_spec("whisper") is not None, "recommended",
         "Press Set up. Without it clips are made without captions.")
    item("faster-whisper (captions in the editor)", importlib.util.find_spec("faster_whisper") is not None, "recommended",
         "python -m pip install faster-whisper")
    item("yt-dlp (YouTube videos)", have(tools.get("yt_dlp", "yt-dlp")) or importlib.util.find_spec("yt_dlp") is not None,
         "recommended", "winget install yt-dlp.yt-dlp")
    edge = [Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe"]
    item("Microsoft Edge (draws the hook text)", any(p.exists() for p in edge) or not NT, "required",
         "Install Microsoft Edge: it draws the hook text on shorts.")
    # really load it: OpenCV 5 installs fine but no longer has the face finder
    cv = subprocess.run([sys.executable, "-c", "import cv2; cv2.CascadeClassifier"], capture_output=True, timeout=60,
                        creationflags=subprocess.CREATE_NO_WINDOW if NT else 0)
    item("OpenCV (finds the webcam, follows the streamer)", cv.returncode == 0, "recommended",
         'python -m pip install "opencv-python-headless<5"')
    item("Sound + on-screen events (optional detector)",
         importlib.util.find_spec("onnxruntime") is not None and any((CW_ROOT / "tools" / "sound-model").rglob("*.onnx")),
         "optional", "Press Set up.")
    return out


def run_setup():
    """setup.ps1 in its own PowerShell window (it installs with winget and shows its progress there)."""
    if not NT:
        raise RuntimeError("Setup is for Windows. On macOS/Linux install streamlink and ffmpeg with your package manager.")
    script = CW_ROOT / "setup.ps1"
    if not script.exists():
        raise RuntimeError("setup.ps1 is missing from the ClipWatcher folder.")
    py = sys.executable.replace("'", "''")
    cmd = (f"& '{str(script).replace(chr(39), chr(39) * 2)}'; "
           f"& '{py}' -m pip install -r '{str(HERE / 'requirements.txt').replace(chr(39), chr(39) * 2)}'; "
           "Write-Host ''; Write-Host 'All done. You can go back to Shorts studio; this window closes in 15 seconds.' -ForegroundColor Green; "
           "Start-Sleep 15")
    subprocess.Popen(["powershell", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                     cwd=str(CW_ROOT), creationflags=subprocess.CREATE_NEW_CONSOLE)


# ================================================================== library ====
def library(cid: str | None) -> dict:
    dl = ctx.dl_dir()
    have = {p.name for p in dl.iterdir()} if dl.exists() else set()
    chans = []
    for c in all_channels():
        if "error" in c or (cid and c["id"] != cid):
            continue
        shorts = shorts_in(c)
        by_clip = {s["clip"]: s for s in shorts if s["clip"]}
        clips = []
        for m in clip_metas(c):
            s = by_clip.get(m["name"])
            raw_name, short_name = editor_names(c, m["name"])
            clips.append({
                "name": m["name"], "file": m["files"]["clip"], "maybe": m["_maybe"],
                "start": m.get("start_ms", 0) / 1000, "duration": m.get("duration", 0),
                "score": round(m.get("final_score", 0), 1), "mood": m.get("dominant", ""),
                "has_srt": bool((m["files"].get("srt") and (m["_dir"] / m["files"]["srt"]).exists())),
                "short": s and {"file": s["file"], "title": s["title"], "has_project": s["has_project"], "post": s["post"]},
                "editing": {"raw": raw_name in have, "short": short_name in have},
                "edit_names": {"raw": raw_name, "short": short_name},
            })
        orphans = [s for s in shorts if not s["clip"] or s["clip"] not in {m["name"] for m in clip_metas(c)}]
        chans.append({"id": c["id"], "display": c["display"], "key": c["key"], "clips": clips,
                      "other_shorts": orphans})
    exports = []
    od = ctx.out_dir()
    if od.is_dir():
        for p in sorted(od.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True):
            exports.append({"file": p.name, "title": p.stem, "mtime": p.stat().st_mtime,
                            "mb": round(p.stat().st_size / 1e6, 1), "post": _read(p.with_suffix(".txt"))})
    return {"channels": chans, "exports": exports}


def editor_names(c: dict, clip: str) -> tuple[str, str]:
    """The editor's names for a clip: the raw one and the automatic short's editable copy."""
    pre = "" if c["id"] == "main" else f"{c['display']} "
    return f"{pre}{clip}.mp4", f"{pre}{clip} (auto short).mp4"


def find_meta(c: dict, clip: str) -> dict:
    for m in clip_metas(c):
        if m["name"] == clip:
            return m
    raise HTTPException(404, f"No clip called {clip}")


def link_or_copy(src: Path, dest: Path):
    """A hard link (no extra disk space, same drive) or else a copy."""
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copy2(src, tmp)
    os.replace(tmp, dest)


def auto_settings(c: dict, m: dict, s: dict | None) -> dict:
    """The automatic short as editor settings: what ClipWatcher saved with it (.project.json), or
    for shorts made before it saved projects, the channel's own layout + its post text."""
    if s and s.get("has_project"):
        proj = json.loads((c["shorts_dir"] / s["file"]).with_suffix(".project.json").read_text(encoding="utf-8"))
        return dict(proj["settings"])
    st = {"layout": "split", "cam": c["cam_box"] or [0.0, 0.0, 0.25, 0.30], "cam_share": c["cam_share"],
          "cam_detected": bool(c["cam_box"]), "hashtags": c["hashtags"], "mention": c["mention"],
          "name": c["title_name"], "caption_size": c["caption_size"], "caption_margin": c["caption_margin"],
          "hook_size": c["hook_size"]}
    if s:
        post = (s.get("post") or "").strip().splitlines()
        st.update(title=post[0] if post else s["title"], auto_text=True)
    return st


def open_clip(cid: str, clip: str, mode: str, reset: bool) -> dict:
    c = get_channel(cid)
    m = find_meta(c, clip)
    src = m["_dir"] / m["files"]["clip"]
    raw_name, short_name = editor_names(c, clip)
    name = short_name if mode == "short" else raw_name
    dl = ctx.dl_dir()
    dl.mkdir(parents=True, exist_ok=True)
    dest = dl / name
    if dest.exists() and not (os.path.samefile(src, dest) or dest.stat().st_size == src.stat().st_size):
        raise RuntimeError(f"There's already a different video called {name} in the editor's clips.")
    if not dest.exists():
        link_or_copy(src, dest)
    srt = m["_dir"] / m["files"].get("srt", m["name"] + ".srt")
    if srt.exists() and (reset or not dest.with_suffix(".srt").exists()):
        shutil.copyfile(srt, dest.with_suffix(".srt"))          # a copy: editing captions mustn't change the clip's own
    edit = dest.with_suffix(".edit.json")
    if reset or not edit.exists():
        if mode == "short":
            s = next((x for x in shorts_in(c) if x["clip"] == clip), None)
            st = auto_settings(c, m, s)
        else:
            st = {"layout": "split", "cam": c["cam_box"] or [0.0, 0.0, 0.25, 0.30], "cam_share": c["cam_share"],
                  "cam_detected": bool(c["cam_box"]), "hashtags": c["hashtags"], "mention": c["mention"],
                  "name": c["title_name"], "auto_text": True}     # the editor suggests a hook + title, as for any new clip
        if reset and edit.exists():
            os.replace(edit, edit.with_suffix(".json.before-reset"))
        edit.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"name": name}


# ================================================================ thumbnails ====
_thumb_pool = ThreadPoolExecutor(max_workers=3)


def thumb(p: Path, at: float | None) -> Path:
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    out = THUMB_DIR / f"lib_{zlib.crc32(f'{p}|{p.stat().st_mtime}'.encode()):08x}.jpg"
    if not out.exists():
        tmp = out.with_suffix(".tmp.jpg")
        subprocess.run([ctx.ffmpeg(), "-v", "error", "-y", "-ss", str(at if at is not None else 1.0), "-i", str(p),
                        "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "5", str(tmp)],
                       capture_output=True, timeout=60)
        if not tmp.exists():
            raise HTTPException(500, "Couldn't make a thumbnail")
        os.replace(tmp, out)
    return out


def lib_file(kind: str, cid: str, name: str) -> Path:
    """kind: clip (a raw clip), short (an automatic short), export (yours). Nothing outside those folders."""
    if kind == "export":
        base = ctx.out_dir().resolve()
    else:
        c = get_channel(cid)
        if kind == "short":
            base = c["shorts_dir"].resolve()
        elif kind == "clip":
            base = c["clips_dir"].resolve()
            if not (base / name).is_file():
                base = (c["clips_dir"] / "maybe").resolve()
        else:
            raise HTTPException(404)
    p = (base / name).resolve()
    if p.parent != base or not p.is_file() or p.suffix.lower() != ".mp4":
        raise HTTPException(404, "No such video")
    return p


# ======================================================================= api ====
async def _body(req: Request) -> dict:
    try:
        return await req.json()
    except Exception:
        return {}


def _err(e: Exception, code: int = 400):
    return JSONResponse({"error": str(e)[:400]}, code)


async def api_studio(req: Request):
    snap = studio.snapshot()
    snap["channels"] = await run_in_threadpool(channel_rows)
    snap["cw_found"] = cw_ok()
    snap["cw_dir"] = str(CW_ROOT)
    return JSONResponse(snap)


async def api_watch_start(req: Request):
    b = await _body(req)
    try:
        studio.start_watch(b.get("channels") or None, bool(b.get("shorts", True)))
    except (RuntimeError, HTTPException) as e:
        return _err(e)
    return JSONResponse({"ok": True})


async def api_watch_stop(req: Request):
    studio.stop_watch()
    return JSONResponse({"ok": True})


async def api_link(req: Request):
    """{link, top: a number or "auto", shorts}: starts whatever fits the link and says what it was."""
    b = await _body(req)
    try:
        top = 0 if b.get("top", "auto") == "auto" else max(1, int(b["top"]))
        r = await run_in_threadpool(studio.open_link, str(b.get("link", "")), top, bool(b.get("shorts", True)))
    except HTTPException as e:
        return _err(Exception(e.detail))
    except (RuntimeError, ValueError, TypeError, OSError) as e:
        return _err(e)
    return JSONResponse(r)


async def api_vod_stop(req: Request):
    studio.stop_vod()
    return JSONResponse({"ok": True})


async def api_channel_add(req: Request):
    b = await _body(req)
    try:
        cid = add_channel(str(b.get("platform", "twitch")), str(b.get("channel", "")), str(b.get("display", "")),
                          str(b.get("game", "")), str(b.get("hashtags", "")))
    except (ValueError, OSError) as e:
        return _err(e)
    return JSONResponse({"id": cid})


async def api_channel_update(req: Request):
    """Change a channel's settings: enabled, display name, game, hashtags, mention."""
    c = get_channel(req.path_params["cid"])
    b = await _body(req)
    changes = []
    if "enabled" in b:
        changes.append(("stream", "enabled", bool(b["enabled"])))
    for k, sec, key in (("display", "shorts", "display_name"), ("game", "shorts", "game"),
                        ("hashtags", "shorts", "hashtags"), ("mention", "shorts", "mention")):
        if k in b:
            v = str(b[k]).strip()[:200]
            if k == "display" and not v:
                return _err(ValueError("The name can't be empty."))
            changes.append((sec, key, v))
            if k == "display":
                changes.append(("shorts", "title_name", v))
    try:
        write_config(c["config"], changes)
    except (OSError, tomllib.TOMLDecodeError) as e:
        return _err(e)
    return JSONResponse({"ok": True, "restart": bool(studio.watching())})


async def api_setup(req: Request):
    return JSONResponse({"checks": await run_in_threadpool(setup_checks)})


async def api_setup_run(req: Request):
    try:
        run_setup()
    except (RuntimeError, OSError) as e:
        return _err(e)
    return JSONResponse({"ok": True})


async def api_library(req: Request):
    return JSONResponse(await run_in_threadpool(library, req.query_params.get("channel") or None))


async def api_library_open(req: Request):
    b = await _body(req)
    try:
        r = await run_in_threadpool(open_clip, str(b.get("channel", "")), str(b.get("clip", "")),
                                    "short" if b.get("mode") == "short" else "raw", bool(b.get("reset")))
    except (RuntimeError, OSError, ValueError, KeyError) as e:
        return _err(e)
    return JSONResponse(r)


async def media_lib_file(req: Request):
    p = lib_file(req.path_params["kind"], req.path_params["cid"], req.path_params["name"])
    return FileResponse(p)


async def media_lib_thumb(req: Request):
    p = lib_file(req.path_params["kind"], req.path_params["cid"], req.path_params["name"])
    at = req.query_params.get("at")
    loop_at = float(at) if at else None
    import asyncio
    out = await asyncio.get_running_loop().run_in_executor(_thumb_pool, thumb, p, loop_at)
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


async def api_lib_reveal(req: Request):
    b = await _body(req)
    try:
        p = lib_file(str(b.get("kind")), str(b.get("channel", "")), str(b.get("name", "")))
    except HTTPException as e:
        return _err(Exception(e.detail), 404)
    if NT:
        subprocess.Popen(["explorer", f"/select,{p}"])
    else:
        subprocess.Popen(["xdg-open" if sys.platform != "darwin" else "open", str(p.parent)])
    return JSONResponse({"ok": True})


routes = [
    Route("/api/studio", api_studio),
    Route("/api/studio/watch/start", api_watch_start, methods=["POST"]),
    Route("/api/studio/watch/stop", api_watch_stop, methods=["POST"]),
    Route("/api/studio/link", api_link, methods=["POST"]),
    Route("/api/studio/vod/stop", api_vod_stop, methods=["POST"]),
    Route("/api/studio/channels", api_channel_add, methods=["POST"]),
    Route("/api/studio/channels/{cid}", api_channel_update, methods=["PUT"]),
    Route("/api/studio/setup", api_setup),
    Route("/api/studio/setup/run", api_setup_run, methods=["POST"]),
    Route("/api/library", api_library),
    Route("/api/library/open", api_library_open, methods=["POST"]),
    Route("/api/library/reveal", api_lib_reveal, methods=["POST"]),
    Route("/media/libfile/{kind}/{cid}/{name}", media_lib_file),
    Route("/media/libthumb/{kind}/{cid}/{name}", media_lib_thumb),
]
