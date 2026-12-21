"""app.py: Shorts studio, as a small local web app: the clip watcher (studio.py), the library and the editor.

    python app.py            (or double-click "Start Shorts Studio.bat")  ->  http://localhost:8501

The page (web/) shows a live preview drawn straight from the original video, so it plays,
pauses and seeks instantly. This server does the heavy work: Google Drive downloads,
captions (Whisper), hook ideas (hooks.py), the hook image and the final render (make_shorts.py).

Files: clips go to "drive downloads/", each with its settings (<video>.edit.json) and captions
(<video>.srt). Music / sound effects go to "audio downloads/". Finished shorts + post captions
go to "ready to upload/".
"""
from __future__ import annotations

import os
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")       # the fast downloader runs out of memory on this PC
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")    # numpy reserves ~30 MB per CPU thread otherwise (600+ MB here)

import contextlib
import json
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import zlib
from array import array
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import hooks
import make_shorts as ms
import studio

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
DL_DIR = Path(os.environ.get("SHORTS_DL_DIR", HERE / "drive downloads")).resolve()
OUT_DIR = Path(os.environ.get("SHORTS_OUT_DIR", ms.OUT_ROOT)).resolve()
AUDIO_DIR = Path(os.environ.get("SHORTS_AUDIO_DIR", HERE / "audio downloads")).resolve()
HOOK_DIR = Path(os.environ.get("TEMP", str(HERE))) / "clipwatch_hooks"
MEDIA_DIR = Path(os.environ.get("SHORTS_MEDIA_DIR", HERE / "media library")).resolve()   # videos/photos to put in between
THUMB_DIR = Path(os.environ.get("TEMP", str(HERE))) / "clipwatch_thumbs"
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


# ---------------------------------------------------------------- videos ----
def video_path(name: str) -> Path:
    """The clip called `name` inside the downloads folder (nothing outside it)."""
    p = (DL_DIR / name).resolve()
    if p.parent != DL_DIR or not p.is_file() or p.suffix.lower() not in VIDEO_EXT:
        raise HTTPException(404, f"No video called {name}")
    return p


@lru_cache(maxsize=512)
def _probe(path: str, mtime: float) -> dict:
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    s = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", r.stderr)
    dur = int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 60.0
    w, h = (int(s[1]), int(s[2])) if s else (1920, 1080)
    return {"duration": dur, "w": w, "h": h}


def probe(p: Path) -> dict:
    return _probe(str(p), p.stat().st_mtime)


def audio_path(name: str) -> Path:
    """The audio file called `name` inside the audio folder (nothing outside it)."""
    p = (AUDIO_DIR / name).resolve()
    if p.parent != AUDIO_DIR or not p.is_file() or p.suffix.lower() not in AUDIO_EXT | VIDEO_EXT:
        raise HTTPException(404, f"No audio file called {name}")
    return p


def list_audio() -> list[dict]:
    if not AUDIO_DIR.exists():
        return []
    files = [p for p in AUDIO_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT | VIDEO_EXT]
    files.sort(key=lambda p: p.name.lower())
    return [{"name": p.name, "duration": round(probe(p)["duration"], 2)} for p in files]


def media_file(src: str, name: str) -> Path:
    """A video or photo to put on the timeline: from the media library ('media') or another
    downloaded clip ('clips'). Nothing outside those folders."""
    base = DL_DIR if src == "clips" else MEDIA_DIR
    p = (base / name).resolve()
    if p.parent != base or not p.is_file() or p.suffix.lower() not in VIDEO_EXT | IMAGE_EXT:
        raise HTTPException(404, f"No media file called {name}")
    return p


def list_media() -> list[dict]:
    if not MEDIA_DIR.exists():
        return []
    out = []
    for p in sorted(MEDIA_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        ext = p.suffix.lower()
        if not p.is_file() or ext not in VIDEO_EXT | IMAGE_EXT:
            continue
        if ext in IMAGE_EXT:
            out.append({"name": p.name, "kind": "image"})
        else:
            i = probe(p)
            out.append({"name": p.name, "kind": "video", "duration": round(i["duration"], 2), "w": i["w"], "h": i["h"]})
    return out


@lru_cache(maxsize=256)
def _has_audio(path: str, mtime: float) -> bool:
    return ms.has_audio_stream(ffmpeg_exe(), Path(path))


def has_audio(p: Path) -> bool:
    return _has_audio(str(p), p.stat().st_mtime)


def filmstrip(p: Path) -> Path:
    """A row of small frames across the whole video (for the timeline). Cached."""
    dur = probe(p)["duration"]
    n = max(2, min(60, int(dur / 1.5) + 1))
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    out = THUMB_DIR / f"{zlib.crc32(f'{p}|{p.stat().st_mtime}'.encode()):08x}_{n}.jpg"
    if not out.exists():
        tmp = out.with_suffix(".tmp.jpg")
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", str(p), "-vf",
                        f"fps={n / max(dur, 0.1):.5f},scale=-2:72,tile={n}x1", "-frames:v", "1", "-q:v", "6", str(tmp)],
                       capture_output=True, timeout=180)
        if not tmp.exists():
            raise HTTPException(500, "Couldn't make the filmstrip")
        os.replace(tmp, out)
    return out


def list_videos() -> list[dict]:
    if not DL_DIR.exists():
        return []
    vids = [p for p in DL_DIR.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT]
    vids.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "mb": round(p.stat().st_size / 1e6, 1), "duration": round(probe(p)["duration"], 2),
             "edited": p.with_suffix(".edit.json").exists()} for p in vids]


def load_settings(video: Path) -> dict:
    info = probe(video)
    s = {
        "layout": "full" if info["h"] > info["w"] else "split",
        "cam": [0.0, 0.0, 0.25, 0.30], "cam_share": 0.38, "cam_detected": False,
        "game_zoom": 1.0, "game_x": None, "game_y": 0.5,
        "hook": "Wait for it…", "emoji": "😭😭", "hook_size": 66, "hook_y": None,
        "show_caps": True, "caption_size": 54, "caption_margin": 330, "caption_color": "#FFFFFF",
        "title": video.stem, "hashtags": "#gta6 #fyp #twitch", "mention": "",
        "name": "", "trim": None, "auto_text": True,
        # extra sounds over the clip's own: [{id, file, start, in, dur, volume, fade_in, fade_out}]
        "overlays": [], "orig_volume": 1.0,
        # the video track, in order: pieces of this clip + other videos / photos in between
        #   {id, type: "main", in, out} | {id, type: "video", src, file, in, out, volume, fit}
        #   | {id, type: "image", src, file, dur, fit}        (src: "media" | "clips"; fit: "fit" | "fill")
        #   | {id, type: "gap", dur}  (black: left by edits with the magnet off)
        #   | {id, type: "freeze", of: "main", at, dur} | {id, type: "freeze", of: "video", src, file, at, dur, fit}
        # overlays' "start" is a time in the finished short.
        "timeline": None,
        # when the hook shows, in the short: [{id, start, end}] (None = the whole time)
        "hook_spans": None,
    }
    saved = {}
    try:
        saved = json.loads(video.with_suffix(".edit.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    s.update(saved)
    if saved and "auto_text" not in saved:
        # saved by the old editor (it saved on open): fill in a hook/title only if they're still the defaults
        s["auto_text"] = s["hook"] == "Wait for it…" and s["title"] == video.stem
    if not s.get("timeline"):
        # settings from before the timeline: the kept part (trim) becomes the one piece, and the
        # sounds, which were timed on the original clip, move to times in the short
        a, b = s["trim"] if s.get("trim") else (0.0, info["duration"])
        s["timeline"] = [{"id": "m1", "type": "main", "in": round(a, 3), "out": round(b, 3)}]
        s["overlays"] = [dict(o, start=round(float(o.get("start", 0)) - a, 3)) for o in s.get("overlays") or []]
        s["trim"] = None
    return s


def timeline_items(video: Path, s: dict) -> list[dict]:
    """The settings' timeline, checked and with real files + lengths, for make_shorts.render_timeline."""
    full = probe(video)["duration"]
    items = []
    for it in s.get("timeline") or []:
        t = it.get("type")
        if t == "main":
            a = max(0.0, float(it["in"])); b = min(full, float(it["out"]))
            if b - a > 0.05:
                items.append({"type": "main", "in": a, "out": b, "dur": b - a})
            continue
        if t == "gap":                                          # an empty stretch: black
            d = float(it.get("dur", 0))
            if d > 0.02:
                items.append({"type": "gap", "dur": d})
            continue
        if t == "freeze" and it.get("of", "main") == "main":     # a frame of this clip, held
            at = min(max(0.0, float(it.get("at", 0))), max(0.0, full - 0.05))
            items.append({"type": "freeze", "of": "main", "at": at, "dur": max(0.1, float(it.get("dur", 3)))})
            continue
        try:
            p = media_file(it.get("src", "media"), it["file"])
        except HTTPException:
            raise RuntimeError(f"The file {it.get('file')} on the timeline is missing.")
        if t == "freeze":                                       # a frame of another video, held
            d = probe(p)["duration"]
            items.append({"type": "freeze", "of": "video", "path": p, "fit": it.get("fit", "fit"),
                          "at": min(max(0.0, float(it.get("at", 0))), max(0.0, d - 0.05)),
                          "dur": max(0.1, float(it.get("dur", 3)))})
            continue
        if t == "video":
            d = probe(p)["duration"]
            a = max(0.0, float(it.get("in", 0))); b = min(d, float(it.get("out", d)))
            if b - a > 0.05:
                items.append({"type": "video", "path": p, "in": a, "out": b, "dur": b - a, "fit": it.get("fit", "fit"),
                              "volume": float(it.get("volume", 1)), "has_audio": has_audio(p)})
        elif t == "image":
            d = max(0.1, float(it.get("dur", 3)))
            items.append({"type": "image", "path": p, "dur": d, "fit": it.get("fit", "fit")})
    if not items:
        raise RuntimeError("The timeline is empty.")
    return items


def save_settings(video: Path, s: dict):
    video.with_suffix(".edit.json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")


def ass_colour(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def shorts_settings(s: dict) -> dict:
    """Editor settings -> what make_shorts.render_short expects."""
    return {"layout": s["layout"], "cam_box": s["cam"], "cam_share": s["cam_share"],
            "game_zoom": s["game_zoom"], "game_x": s["game_x"], "game_y": s["game_y"],
            "hook_size": s["hook_size"], "hook_y": s["hook_y"], "caption_size": s["caption_size"],
            "caption_margin": s["caption_margin"], "caption_color": ass_colour(s["caption_color"])}


# -------------------------------------------------------------- captions ----
def srt_ts(t: float) -> str:
    m = int(round(max(0.0, t) * 1000))
    return f"{m // 3600000:02d}:{m // 60000 % 60:02d}:{m // 1000 % 60:02d},{m % 1000:03d}"


def save_srt(path: Path, caps):
    path.write_text("\n".join(f"{i}\n{srt_ts(a)} --> {srt_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(caps, 1)),
                    encoding="utf-8")


_whisper_lock = threading.Lock()
MEMORY_HELP = ("Not enough free memory to make captions. Close some apps (Chrome tabs, games) and try again. "
               "This PC has almost no Windows page file; turning it on (System settings → About → Advanced "
               "system settings → Performance → Virtual memory → 'Automatically manage') fixes this for good.")


def detect_layout(video: Path) -> dict:
    """Where the webcam and the gameplay are (camdetect.py, in its own process: memory is tight)."""
    with _whisper_lock:
        r = subprocess.run([sys.executable, str(HERE / "camdetect.py"), str(video)],
                           capture_output=True, timeout=300)
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip()
        if "No module named 'cv2'" in err:
            raise RuntimeError("Auto-detect needs OpenCV: run  python -m pip install \"opencv-python-headless<5\"")
        raise RuntimeError(err.splitlines()[-1] if err else "Auto-detect failed")
    return json.loads(r.stdout.decode("utf-8"))


def lowconf_path(video: Path) -> Path:
    return video.with_suffix(".lowconf.json")


def load_lowconf(video: Path) -> dict[str, list[str]]:
    """caption text -> the words Whisper wasn't sure about in it (saved when captions were made)."""
    try:
        return {r["text"]: r["low"] for r in json.loads(lowconf_path(video).read_text(encoding="utf-8"))}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def caption_rows(video: Path, caps) -> list[dict]:
    """Captions for the page, each with the unsure words that are still in its (maybe edited) text."""
    low = load_lowconf(video)
    out = []
    for a, b, t in caps:
        words = {w.lower().strip(" .,!?\"'") for w in t.split()}
        out.append({"start": a, "end": b, "text": t, "low": [w for w in low.get(t, []) if w.lower() in words]})
    return out


def transcribe(video: Path, size: str, max_words: int) -> tuple[list, str]:
    """Short TikTok-style caption chunks (a few words each) from the spoken audio.
    Runs Whisper in its own process (memory goes back to Windows afterwards); if the
    chosen model can't fit in memory, falls back to the smaller ones.
    Returns (captions, the model that was used)."""
    order = {"small": ["small", "base", "tiny"], "base": ["base", "tiny"]}.get(size, ["base", "tiny"])
    err = ""
    with _whisper_lock:              # one at a time: memory is tight
        for m in order:
            r = subprocess.run([sys.executable, str(HERE / "transcribe.py"), str(video), m, str(max_words)],
                               capture_output=True, timeout=1800)
            if r.returncode == 0:
                return [tuple(c[:3]) + (list(c[3]) if len(c) > 3 else [],) for c in json.loads(r.stdout.decode("utf-8"))], m
            err = r.stderr.decode("utf-8", "replace")
            if not re.search(r"memory|malloc|MemoryError", err, re.I):
                raise RuntimeError(err.strip().splitlines()[-1] if err.strip() else "Whisper failed")
    raise MemoryError(err[-300:])


# ----------------------------------------------------------- google drive ----
def parse_drive(url: str) -> tuple[str, str] | None:
    """('file' | 'folder', id) from any usual Google Drive link, or None."""
    m = re.search(r"/folders/([\w-]{10,})", url)
    if m:
        return "folder", m[1]
    m = re.search(r"/file/d/([\w-]{10,})", url) or re.search(r"[?&]id=([\w-]{10,})", url)
    return ("file", m[1]) if m else None


_folder_cache: dict[tuple[str, str], tuple[float, list]] = {}


def kind_dir(kind: str) -> Path:
    return AUDIO_DIR if kind == "audio" else DL_DIR


def kind_exts(kind: str) -> set[str]:
    return AUDIO_EXT if kind == "audio" else VIDEO_EXT


def list_drive_folder(folder_id: str, kind: str = "video") -> list[dict]:
    """Videos (or audio files) in a shared folder (names + ids), without downloading anything.
    Cached 5 minutes."""
    hit = _folder_cache.get((folder_id, kind))
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    import gdown
    items = gdown.download_folder(id=folder_id, output=str(kind_dir(kind)), quiet=True, use_cookies=False,
                                  skip_download=True) or []
    files = [{"id": f.id, "name": Path(f.path).name} for f in items
             if Path(f.path).suffix.lower() in kind_exts(kind)]
    _folder_cache[(folder_id, kind)] = (time.time(), files)
    return files


class Downloader:
    """Background Drive downloads, several at once, so you can keep editing meanwhile.
    Google slows each single connection down after a while; parallel ones add up."""
    URL = "https://drive.usercontent.google.com/download"

    def __init__(self, workers: int = 4):
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def add(self, file_id: str, name: str | None = None, kind: str = "video") -> bool:
        with self.lock:
            j = self.jobs.get(file_id)
            if j and j["state"] in ("queued", "downloading"):
                return False
            self.jobs[file_id] = {"name": name or file_id, "got": 0, "total": 0, "speed": 0.0,
                                  "state": "queued", "err": "", "kind": kind}
        self.pool.submit(self._run, file_id)
        return True

    def _run(self, fid: str):
        import requests
        j = self.jobs[fid]
        j["state"] = "downloading"
        part = None
        try:
            with requests.get(self.URL, params={"id": fid, "export": "download", "confirm": "t"},
                              stream=True, timeout=60) as r:
                r.raise_for_status()
                if "text/html" in r.headers.get("Content-Type", ""):
                    raise RuntimeError("Google refused it: not shared publicly, or this file hit "
                                       "Google's daily download limit (try again tomorrow)")
                cd = r.headers.get("Content-Disposition", "")
                m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="([^"]+)"', cd)
                if m:
                    j["name"] = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", urllib.parse.unquote(m[1]))
                j["total"] = int(r.headers.get("Content-Length") or 0)
                dest = kind_dir(j["kind"])
                dest.mkdir(parents=True, exist_ok=True)
                out = dest / j["name"]
                part = out.with_name(out.name + f".{fid[:6]}.part")
                t0 = time.time()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
                        j["got"] += len(chunk)
                        j["speed"] = j["got"] / max(0.5, time.time() - t0)
                os.replace(part, out)
                j["state"] = "done"
        except Exception as e:
            j["state"], j["err"] = "failed", str(e)[:200]
            if part:
                part.unlink(missing_ok=True)


downloader = Downloader()


def have_names(kind: str = "video") -> set[str]:
    d = kind_dir(kind)
    return {p.name for p in d.iterdir()} if d.exists() else set()


# ---------------------------------------------------------------- renders ----
renders: dict[str, dict] = {}
render_pool = ThreadPoolExecutor(max_workers=1)      # one at a time: each one uses every CPU core


def run_render(job: dict, video: Path):
    try:
        s = load_settings(video)
        info = probe(video)
        caps = ms.srt_events(video.with_suffix(".srt")) if s["show_caps"] else []
        trim = tuple(s["trim"]) if s.get("trim") else None
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        out = OUT_DIR / f"{ms.safe_filename(s['title']) or video.stem}.mp4"
        job["state"] = "rendering"

        def prog(f):
            job["progress"] = round(f, 3)

        overlays = []
        for ov in s.get("overlays") or []:
            try:
                ap = audio_path(ov["file"])
            except HTTPException:
                raise RuntimeError(f"The audio file {ov['file']} is missing from 'audio downloads'.")
            full = probe(ap)["duration"]
            a_in = max(0.0, float(ov.get("in", 0)))
            dur = ov.get("dur")
            dur = max(0.0, full - a_in) if dur is None else min(float(dur), max(0.0, full - a_in))
            overlays.append(dict(ov, path=ap, **{"in": a_in, "dur": dur}))
        ok, err = ms.render_timeline(ffmpeg_exe(), video, out, shorts_settings(s), ms.plain(s["hook"]), s["emoji"],
                                     caps, timeline_items(video, s), progress=prog, overlays=overlays,
                                     orig_volume=float(s.get("orig_volume", 1.0)),
                                     hook_spans=None if s.get("hook_spans") is None
                                     else [(sp["start"], sp["end"]) for sp in s["hook_spans"]])
        if not ok:
            job.update(state="failed", err=err)
            return
        out.with_suffix(".txt").write_text(f"{s['title']}\n\n{s['mention']} {s['hashtags']}".strip() + "\n",
                                           encoding="utf-8")
        job.update(state="done", progress=1.0, out=out.name)
    except Exception as e:
        job.update(state="failed", err=str(e)[:400])


# -------------------------------------------------------------------- api ----
async def body(req: Request) -> dict:
    try:
        return await req.json()
    except Exception:
        return {}


async def api_state(req: Request):
    return JSONResponse({"videos": list_videos(), "audio": list_audio(), "media": list_media(),
                         "downloads": list(downloader.jobs.values()),
                         "renders": renders})


async def api_video(req: Request):
    v = video_path(req.path_params["name"])
    s = load_settings(v)
    caps = ms.srt_events(v.with_suffix(".srt"))
    return JSONResponse({"name": v.name, "info": probe(v), "settings": s,
                         "captions": caption_rows(v, caps),
                         "has_srt": v.with_suffix(".srt").exists()})


async def api_save_settings(req: Request):
    v = video_path(req.path_params["name"])
    s = load_settings(v)
    s.update({k: val for k, val in (await body(req)).items() if k in s})
    save_settings(v, s)
    return JSONResponse({"ok": True})


async def api_detect(req: Request):
    v = video_path(req.path_params["name"])
    try:
        return JSONResponse(await run_in_threadpool(detect_layout, v))
    except Exception as e:
        return JSONResponse({"error": str(e)[:300]}, 500)


async def api_save_captions(req: Request):
    v = video_path(req.path_params["name"])
    rows = (await body(req)).get("captions", [])
    caps = []
    for r in rows:
        try:
            a, b, t = float(r["start"]), float(r["end"]), ms.plain(str(r["text"]))
        except (KeyError, TypeError, ValueError):
            continue
        if t:
            caps.append((a, b, t))
    caps.sort(key=lambda c: c[0])
    save_srt(v.with_suffix(".srt"), caps)
    return JSONResponse({"ok": True, "count": len(caps)})


async def api_transcribe(req: Request):
    v = video_path(req.path_params["name"])
    b = await body(req)
    size = b.get("model", "base") if b.get("model") in ("base", "small") else "base"
    try:
        caps, used = await run_in_threadpool(transcribe, v, size, int(b.get("max_words", 3)))
    except MemoryError:
        return JSONResponse({"error": MEMORY_HELP}, 500)
    except Exception as e:
        return JSONResponse({"error": f"Couldn't make captions: {e}"}, 500)
    rows = [(a, b, ms.plain(t), low) for a, b, t, low in caps]
    save_srt(v.with_suffix(".srt"), [(a, b, t) for a, b, t, _ in rows])
    lowconf_path(v).write_text(json.dumps([{"text": t, "low": low} for _, _, t, low in rows if low], ensure_ascii=False),
                               encoding="utf-8")
    return JSONResponse({"captions": [{"start": a, "end": b, "text": t, "low": low} for a, b, t, low in rows],
                         "model": used, "fallback": used != size})


async def api_suggest(req: Request):
    v = video_path(req.path_params["name"])
    b = await body(req)
    caps = ms.srt_events(v.with_suffix(".srt"))
    ideas = await run_in_threadpool(hooks.suggest, ffmpeg_exe(), v, caps, str(b.get("name", "")),
                                    int(b.get("seed", 0)))
    return JSONResponse(ideas)


async def api_hook_png(req: Request):
    q = req.query_params
    text, emoji = ms.plain(q.get("text", ""))[:200], q.get("emoji", "")[:20]
    size = max(20, min(140, int(float(q.get("size", 66)))))
    if not text:
        raise HTTPException(404)
    HOOK_DIR.mkdir(parents=True, exist_ok=True)
    out = HOOK_DIR / f"page_{zlib.crc32(f'{text}|{emoji}|{size}'.encode()):08x}.png"
    if not out.exists():
        ok = await run_in_threadpool(ms.render_hook_png, text, emoji, out, {"hook_size": size})
        if not ok:
            raise HTTPException(500, "Microsoft Edge is needed to draw the hook")
    return FileResponse(out, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


async def api_render(req: Request):
    v = video_path(req.path_params["name"])
    jid = uuid.uuid4().hex[:8]
    renders[jid] = {"id": jid, "video": v.name, "state": "queued", "progress": 0.0, "out": "", "err": ""}
    render_pool.submit(run_render, renders[jid], v)
    return JSONResponse({"job": jid})


async def api_drive_open(req: Request):
    b = await body(req)
    kind = "audio" if b.get("kind") == "audio" else "video"
    url = str(b.get("url", "")).strip()
    kid = parse_drive(url)
    if not kid:
        return JSONResponse({"error": "That doesn't look like a Google Drive file or folder link."}, 400)
    if kid[0] == "file":
        return JSONResponse({"kind": "file", "id": kid[1]})
    try:
        files = await run_in_threadpool(list_drive_folder, kid[1], kind)
    except Exception as e:
        return JSONResponse({"kind": "folder", "id": kid[1],
                             "error": "Couldn't read the folder. Check that it's shared as 'Anyone with the "
                                      f"link'.\n\nDetails: {str(e)[:200]}"})
    have = have_names(kind)
    return JSONResponse({"kind": "folder", "id": kid[1],
                         "files": [dict(f, have=f["name"] in have) for f in files]})


async def api_drive_download(req: Request):
    """{"files": [{id, name}]} to fetch those, or {"url": ...} to fetch everything at a link."""
    b = await body(req)
    kind = "audio" if b.get("kind") == "audio" else "video"
    have = have_names(kind)
    files = b.get("files")
    if files is None:
        kid = parse_drive(str(b.get("url", "")))
        if not kid:
            return JSONResponse({"error": "That doesn't look like a Google Drive file or folder link."}, 400)
        if kid[0] == "file":
            downloader.add(kid[1], kind=kind)
            return JSONResponse({"queued": 1, "skipped": 0})
        try:
            files = await run_in_threadpool(list_drive_folder, kid[1], kind)
        except Exception as e:
            return JSONResponse({"error": "Couldn't read the folder. Check that it's shared as 'Anyone with the "
                                          f"link'.\n\n{str(e)[:200]}"}, 400)
    n = sum(downloader.add(f["id"], f.get("name"), kind) for f in files if f.get("name") not in have)
    return JSONResponse({"queued": n, "skipped": len(files) - n})


async def media_src(req: Request):
    return FileResponse(video_path(req.path_params["name"]))       # supports seeking (Range requests)


async def media_audio(req: Request):
    return FileResponse(audio_path(req.path_params["name"]))


async def media_lib(req: Request):
    """/media/lib/{src}/{name}: a video or photo for the timeline (src = media | clips)."""
    return FileResponse(media_file(req.path_params["src"], req.path_params["name"]))


async def media_strip(req: Request):
    """/media/strip/{src}/{name}: filmstrip of a video (src = media | clips)."""
    p = media_file(req.path_params["src"], req.path_params["name"])
    return FileResponse(await run_in_threadpool(filmstrip, p), headers={"Cache-Control": "max-age=86400"})


async def api_media_upload(req: Request):
    """Body = the file's bytes, ?name=<its file name>. Saved into the media library (a new name if taken)."""
    raw = Path(req.query_params.get("name", "")).name.strip()
    stem, ext = Path(raw).stem, Path(raw).suffix.lower()
    if not stem or ext not in VIDEO_EXT | IMAGE_EXT:
        return JSONResponse({"error": f"'{raw}' isn't a video or photo this editor can use "
                                      f"({', '.join(sorted(VIDEO_EXT | IMAGE_EXT))})."}, 400)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)[:120]
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    p, n = MEDIA_DIR / f"{stem}{ext}", 2
    while p.exists():
        p, n = MEDIA_DIR / f"{stem} ({n}){ext}", n + 1
    tmp = p.with_name(p.name + ".part")
    try:
        with open(tmp, "wb") as f:
            async for chunk in req.stream():
                f.write(chunk)
        os.replace(tmp, p)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        return JSONResponse({"error": f"Upload failed: {e}"}, 500)
    return JSONResponse({"name": p.name, "kind": "image" if ext in IMAGE_EXT else "video"})


async def api_media_delete(req: Request):
    p = media_file("media", req.path_params["name"])
    p.unlink(missing_ok=True)
    return JSONResponse({"ok": True})


async def media_out(req: Request):
    p = (OUT_DIR / req.path_params["name"]).resolve()
    if p.parent != OUT_DIR or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@lru_cache(maxsize=64)
def _peaks(path: str, mtime: float, rate: int = 50) -> list[int]:
    """Loudness of the sound, `rate` values a second, 0-255 (for drawing waveforms)."""
    sr = 4000
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                       capture_output=True, timeout=300)
    a = array("h")
    a.frombytes(r.stdout[:len(r.stdout) // 2 * 2])
    n = sr // rate
    out = []
    for i in range(0, len(a), n):
        c = a[i:i + n]
        out.append(min(255, max(max(c), -min(c)) * 255 // 32767))
    return out


async def media_wave(req: Request):
    """/media/wave/{src}/{name}: waveform of a clip ('clips'), media file ('media') or sound ('audio')."""
    src, name = req.path_params["src"], req.path_params["name"]
    p = video_path(name) if src == "clips" else audio_path(name) if src == "audio" else media_file("media", name)
    peaks = await run_in_threadpool(_peaks, str(p), p.stat().st_mtime)
    return JSONResponse({"rate": 50, "peaks": peaks}, headers={"Cache-Control": "max-age=86400"})


async def api_reveal(req: Request):
    """Show a finished short in File Explorer (or open the 'ready to upload' folder)."""
    name = str((await body(req)).get("name") or "")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = (OUT_DIR / name).resolve() if name else OUT_DIR
    if name and (p.parent != OUT_DIR or not p.is_file()):
        return JSONResponse({"error": "That short isn't in 'ready to upload' any more."}, 404)
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", f"/select,{p}"] if name else ["explorer", str(p)])
        else:
            subprocess.Popen(["xdg-open" if sys.platform != "darwin" else "open", str(p.parent if name else p)])
    except OSError as e:
        return JSONResponse({"error": f"Couldn't open the folder: {e}"}, 500)
    return JSONResponse({"ok": True, "folder": str(OUT_DIR)})


class FreshStatic(StaticFiles):
    """The page's own files: the browser re-checks them every time (cheap: unchanged files
    come back as '304 not modified'), so edits to the editor show up without a hard refresh."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "no-cache"
        return r


@contextlib.asynccontextmanager
async def lifespan(app):
    yield
    await run_in_threadpool(studio.studio.shutdown)     # closing the app stops the clip watcher cleanly


async def index(req: Request):
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


app = Starlette(routes=[
    Route("/", index),
    Route("/api/state", api_state),
    Route("/api/video/{name}", api_video),
    Route("/api/video/{name}/settings", api_save_settings, methods=["PUT"]),
    Route("/api/video/{name}/captions", api_save_captions, methods=["PUT"]),
    Route("/api/video/{name}/detect", api_detect, methods=["POST"]),
    Route("/api/video/{name}/transcribe", api_transcribe, methods=["POST"]),
    Route("/api/video/{name}/suggest", api_suggest, methods=["POST"]),
    Route("/api/video/{name}/render", api_render, methods=["POST"]),
    Route("/api/hook.png", api_hook_png),
    Route("/api/drive/open", api_drive_open, methods=["POST"]),
    Route("/api/drive/download", api_drive_download, methods=["POST"]),
    Route("/media/src/{name}", media_src),
    Route("/media/out/{name}", media_out),
    Route("/media/audio/{name}", media_audio),
    Route("/media/lib/{src}/{name}", media_lib),
    Route("/media/strip/{src}/{name}", media_strip),
    Route("/media/wave/{src}/{name}", media_wave),
    Route("/api/reveal", api_reveal, methods=["POST"]),
    Route("/api/media/upload", api_media_upload, methods=["POST"]),
    Route("/api/media/{name}", api_media_delete, methods=["DELETE"]),
    *studio.routes,
    Mount("/static", FreshStatic(directory=WEB)),
], lifespan=lifespan)

# studio reads the editor's folders when it needs them (they can change at start-up, below)
studio.ctx.dl_dir = lambda: DL_DIR
studio.ctx.out_dir = lambda: OUT_DIR
studio.ctx.ffmpeg = ffmpeg_exe
studio.ctx.safe_filename = ms.safe_filename


if __name__ == "__main__":
    for flag, var in (("--dl-dir", "DL_DIR"), ("--out-dir", "OUT_DIR"), ("--audio-dir", "AUDIO_DIR")):     # other folders (for testing)
        if flag in sys.argv:
            globals()[var] = Path(sys.argv[sys.argv.index(flag) + 1]).resolve()
    if "--cw-dir" in sys.argv:                                                     # another ClipWatcher folder
        studio.CW_ROOT = Path(sys.argv[sys.argv.index("--cw-dir") + 1]).resolve()
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else int(os.environ.get("PORT", 8501))
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: __import__("webbrowser").open(f"http://localhost:{port}")).start()
    print(f"Shorts studio: http://localhost:{port}   (keep this window open; closing it stops the app and the clip watcher)")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
