"""Shared helpers: config loading, logging, buffer index, JSON-lines tailing.

Every script imports this. Standard library only.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------- config ----
def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _load_raw(path: Path, depth: int = 0) -> dict:
    """Read one TOML file. `extends = "other.toml"` at the top inherits every setting
    from that file; this file only needs the settings it changes."""
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    here = path.resolve().parent
    # tool paths containing a slash are relative to the file that names them
    for key, val in cfg.get("tools", {}).items():
        if isinstance(val, str) and ("/" in val or "\\" in val) and not Path(val).is_absolute():
            cfg["tools"][key] = str(here / val)
    parent = cfg.pop("extends", None)
    if parent and depth < 5:
        cfg = _merge(_load_raw(here / parent, depth + 1), cfg)
    return cfg


def load_config(path: str | Path | None = None) -> dict:
    """Read config.toml and turn the [paths] entries into absolute Paths
    (relative to the folder of the config file that was asked for)."""
    path = Path(path or os.environ.get("CLIPWATCH_CONFIG") or ROOT / "config.toml")
    cfg = _load_raw(path)
    base = path.resolve().parent
    for key, val in cfg["paths"].items():
        p = Path(val)
        cfg["paths"][key] = p if p.is_absolute() else base / p
    for key in ("buffer_dir", "clips_dir", "logs_dir", "queue_dir"):
        cfg["paths"][key].mkdir(parents=True, exist_ok=True)
    (cfg["paths"]["clips_dir"] / "maybe").mkdir(exist_ok=True)
    holds_dir(cfg).mkdir(exist_ok=True)
    return cfg


# -------------------------------------------------------------- platform ----
def platform(cfg: dict) -> str:
    """'twitch' (default) or 'youtube', from [stream] platform."""
    p = str(cfg["stream"].get("platform", "twitch")).strip().lower()
    if p not in ("twitch", "youtube"):
        raise ValueError(f'[stream] platform must be "twitch" or "youtube", not "{p}"')
    return p


def channel_name(cfg: dict) -> str:
    """The channel as a plain lowercase name ('lacy', '@SomeHandle' -> 'somehandle')."""
    ch = str(cfg["stream"]["channel"]).strip().rstrip("/")
    ch = ch.rsplit("/", 1)[-1] if "/" in ch else ch
    return ch.lstrip("@#").lower()


def channel_url(cfg: dict) -> str:
    """Public link to the channel, for credit lines and reports."""
    ch = str(cfg["stream"]["channel"]).strip().rstrip("/")
    if platform(cfg) == "twitch":
        return f"https://twitch.tv/{ch.lstrip('#').lower()}"
    if ch.startswith("http"):
        return ch
    if ch.startswith("UC") and len(ch) == 24:          # YouTube channel id
        return f"https://www.youtube.com/channel/{ch}"
    return f"https://www.youtube.com/@{ch.lstrip('@')}"


def live_url(cfg: dict) -> str:
    """What streamlink records. YouTube: a fixed [stream] video_id, else the channel's /live page."""
    if platform(cfg) == "youtube":
        vid = cfg["stream"].get("video_id")
        return f"https://www.youtube.com/watch?v={vid}" if vid else channel_url(cfg) + "/live"
    return f"twitch.tv/{channel_name(cfg)}"


def credit_url(m: dict) -> str:
    """Channel link stored in a clip's metadata (older clips are all Twitch)."""
    return m.get("channel_url") or f"https://twitch.tv/{m.get('channel', '')}"


def yt_dlp_cmd(cfg: dict) -> list[str] | None:
    """How to run yt-dlp: the [tools] yt_dlp program, or `python -m yt_dlp`. None if missing."""
    import shutil
    exe = cfg["tools"].get("yt_dlp", "yt-dlp")
    if shutil.which(exe) or Path(exe).is_file():
        return [exe]
    import importlib.util
    if importlib.util.find_spec("yt_dlp"):
        return [sys.executable, "-m", "yt_dlp"]
    return None


def disable_quickedit():
    """Windows: a click in the console window starts "Select" mode, which freezes
    every program writing to that window (recorder, cutter...) until Esc is pressed.
    Turn QuickEdit off for this window so a stray click can't stall the watcher."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-10)                   # console input
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):
            k32.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)  # -QUICK_EDIT +EXTENDED_FLAGS
    except Exception:
        pass


def keep_awake():
    """Windows: stop the PC from sleeping AND the screen from turning off while this
    process runs (like a video player does). On laptops with Modern Standby, the
    screen turning off sends the PC to standby, which pauses recording and chat.
    Released automatically when the process exits. Returns True if it worked."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED))
    except Exception:
        return False


def video_codec_args(cfg: dict, crf=None, preset=None) -> list[str]:
    """ffmpeg video-encoder arguments. [clip] encoder = "h264_amf" uses the AMD GPU's
    hardware encoder (frees the CPU for recording + captions); "libx264" uses the CPU.
    crf (x264 quality, lower = better) is mapped to the GPU encoder's quantiser."""
    c = cfg["clip"]
    crf = int(crf if crf is not None else c.get("crf", 17))
    enc = c.get("encoder", "libx264")
    if enc in ("h264_amf", "hevc_amf"):
        q = max(10, crf + 1)
        return ["-c:v", enc, "-quality", "quality", "-rc", "cqp",
                "-qp_i", str(q), "-qp_p", str(q + 2), "-qp_b", str(q + 4)]
    return ["-c:v", "libx264", "-preset", preset or c.get("preset", "veryfast"), "-crf", str(crf)]


def holds_dir(cfg: dict) -> Path:
    """Files in here tell the recorder 'don't delete video after time X yet'."""
    return cfg["paths"]["buffer_dir"] / "holds"


# --------------------------------------------------------------- logging ----
def setup_logging(name: str, cfg: dict) -> logging.Logger:
    """One line per event, to logs/<name>.log and to the console."""
    log = logging.getLogger(name)
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(name)-8s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(cfg["paths"]["logs_dir"] / f"{name}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.handlers[:] = [fh, sh]
    return log


def run_main(main, name: str):
    """Run main(); log crashes with a traceback so watch.py can restart us."""
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.getLogger(name).exception("crashed")
        sys.exit(1)


# ------------------------------------------------------------ json lines ----
def append_jsonl(path: Path, obj: dict) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass  # half-written last line
    return out


class JsonlTail:
    """Follow a growing JSON-lines file, yielding only complete new lines.

    Reads in binary so byte offsets are exact on Windows too.
    """

    def __init__(self, path: Path, from_start: bool = True):
        self.path = path
        self.pos = 0
        self.partial = b""
        if not from_start and path.exists():
            self.pos = path.stat().st_size

    def read_new(self) -> list[dict]:
        if not self.path.exists():
            return []
        if self.path.stat().st_size < self.pos:  # file was replaced/truncated
            self.pos, self.partial = 0, b""
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        lines = (self.partial + data).split(b"\n")
        self.partial = lines.pop()  # incomplete last line (or b"")
        out = []
        for line in lines:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line.decode("utf-8", errors="replace")))
                except json.JSONDecodeError:
                    pass
        return out


def write_json_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ------------------------------------------------------------------ time ----
def utc_stamp(epoch: float) -> str:
    """20261118-153012 style stamp (UTC)."""
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime(epoch))


def utc_iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(epoch))


# ---------------------------------------------------------- buffer index ----
def buffer_chunks(cfg: dict) -> list[dict]:
    """Completed chunks from buffer/index.jsonl that still exist on disk.

    Each entry: {file, start, duration, session}. start is UTC epoch seconds.
    """
    bdir = cfg["paths"]["buffer_dir"]
    out = []
    for e in read_jsonl(bdir / "index.jsonl"):
        if e.get("type") == "chunk" and (bdir / e["file"]).exists():
            out.append(e)
    return out


def session_events(cfg: dict) -> list[dict]:
    return [e for e in read_jsonl(cfg["paths"]["buffer_dir"] / "index.jsonl")
            if e.get("type") in ("session_start", "session_end")]
