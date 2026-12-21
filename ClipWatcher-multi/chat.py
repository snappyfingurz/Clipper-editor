#!/usr/bin/env python3
"""chat.py — read Twitch or YouTube chat anonymously and append it to chat.jsonl.

[stream] platform = "youtube" uses youtube_chat.py; everything below describes Twitch,
and YouTube messages are written in the same format.

Each line: {"ts": <tmi-sent-ts ms>, "user": ..., "text": ..., "type": "msg" | <msg-id>}
USERNOTICEs (sub, resub, subgift, submysterygift, raid, ...) use their msg-id as type.
A {"type": "_connected"} line is written after every (re)connect so the
detector knows when to warm up again.
"""
from __future__ import annotations

import random
import socket
import time

from common import append_jsonl, load_config, run_main, setup_logging

import os
HOST = os.environ.get("CLIPWATCH_IRC_HOST", "irc.chat.twitch.tv")   # override only for tests
PORT = int(os.environ.get("CLIPWATCH_IRC_PORT", "6667"))


def unescape_tag(v: str) -> str:
    out, i = [], 0
    while i < len(v):
        if v[i] == "\\" and i + 1 < len(v):
            out.append({"s": " ", ":": ";", "\\": "\\", "r": "\r", "n": "\n"}.get(v[i + 1], v[i + 1]))
            i += 2
        else:
            out.append(v[i])
            i += 1
    return "".join(out)


def parse(line: str) -> dict:
    """Parse one IRC line into {tags, prefix, command, params, trailing}."""
    tags, prefix = {}, ""
    if line.startswith("@"):
        raw, line = line[1:].split(" ", 1)
        for kv in raw.split(";"):
            k, _, v = kv.partition("=")
            tags[k] = unescape_tag(v)
    if line.startswith(":"):
        prefix, line = line[1:].split(" ", 1)
    trailing = ""
    if " :" in line:
        line, trailing = line.split(" :", 1)
    parts = line.split()
    return {"tags": tags, "prefix": prefix, "command": parts[0] if parts else "",
            "params": parts[1:], "trailing": trailing}


def to_record(m: dict) -> dict | None:
    t = m["tags"]
    ts = int(t.get("tmi-sent-ts") or time.time() * 1000)
    user = t.get("login") or t.get("display-name") or m["prefix"].split("!")[0]
    if m["command"] == "PRIVMSG":
        text = m["trailing"]
        if text.startswith("\x01ACTION ") and text.endswith("\x01"):  # /me
            text = text[8:-1]
        rec = {"ts": ts, "user": user.lower(), "text": text, "type": "msg"}
        # Twitch emotes in the message: "25:0-4,12-16/1902:6-10" -> 3 emote uses
        emotes = t.get("emotes", "")
        n = sum(len(e.split(":", 1)[1].split(",")) for e in emotes.split("/") if ":" in e)
        if n:
            rec["emotes"] = n
        if t.get("emote-only") == "1":
            rec["emote_only"] = True
        return rec
    if m["command"] == "USERNOTICE":
        return {"ts": ts, "user": user.lower(), "text": m["trailing"],
                "type": t.get("msg-id", "usernotice")}
    return None


class ChatReader:
    def __init__(self, cfg, log):
        self.cfg, self.log = cfg, log
        self.channel = cfg["stream"]["channel"].lower().lstrip("#")
        self.out = cfg["paths"]["chat_log"]
        self.count = 0
        self.last_disconnect = None
        self.lived = 0

    def session(self):
        nick = f"justinfan{random.randint(10000, 99999)}"
        s = socket.create_connection((HOST, PORT), timeout=30)
        s.settimeout(30)
        send = lambda x: s.sendall((x + "\r\n").encode("utf-8"))  # noqa: E731
        send("CAP REQ :twitch.tv/tags twitch.tv/commands")
        send(f"NICK {nick}")
        send(f"JOIN #{self.channel}")
        buf, joined, last_rx, last_ping = b"", False, time.time(), time.time()
        connected_at = None
        try:
            while True:
                try:
                    data = s.recv(65536)
                    if not data:
                        raise ConnectionError("server closed the connection")
                    last_rx = time.time()
                except socket.timeout:
                    data = b""
                now = time.time()
                if now - last_rx > 360:
                    raise ConnectionError("no data for 6 minutes")
                if now - last_ping > 240:
                    send("PING :tmi.twitch.tv")
                    last_ping = now
                buf += data
                *lines, buf = buf.split(b"\r\n")
                for raw in lines:
                    line = raw.decode("utf-8", errors="replace")
                    if line.startswith("PING"):
                        send("PONG" + line[4:])
                        continue
                    m = parse(line)
                    cmd = m["command"]
                    if cmd == "JOIN" and not joined:
                        joined, connected_at = True, now
                        gap = None if self.last_disconnect is None else int((now - self.last_disconnect) * 1000)
                        append_jsonl(self.out, {"ts": int(now * 1000), "type": "_connected",
                                                "user": "", "text": "", "gap_ms": gap})
                        self.log.info("chat connected to #%s as %s", self.channel, nick)
                    elif cmd == "RECONNECT":
                        raise ConnectionError("server asked us to reconnect")
                    elif cmd == "NOTICE" and "login" in m["trailing"].lower():
                        raise ConnectionError(m["trailing"])
                    rec = to_record(m)
                    if rec:
                        append_jsonl(self.out, rec)
                        self.count += 1
                        if rec["type"] in ("raid", "submysterygift"):
                            self.log.info("%s from %s", rec["type"], rec["user"])
                        if self.count % 5000 == 0:
                            self.log.info("%d chat messages saved", self.count)
        finally:
            s.close()
            self.last_disconnect = time.time()
            self.lived = time.time() - connected_at if connected_at else 0

    def run(self, stop_at=None):
        backoff = 1
        while stop_at is None or time.time() < stop_at:
            try:
                self.session()
            except (OSError, ConnectionError) as e:
                if self.lived > 60:           # it had been working: retry quickly
                    backoff = 1
                self.log.info("chat disconnected: %s — retrying in %ds", e, backoff)
                if stop_at and time.time() >= stop_at:
                    break
                time.sleep(backoff)
                backoff = min(backoff * 2, 120)


class YouTubeChatReader:
    """YouTube live chat -> chat.jsonl (same records as Twitch). Waits while the channel
    is offline and picks up each new broadcast by itself."""

    def __init__(self, cfg, log):
        self.cfg, self.log = cfg, log
        self.out = cfg["paths"]["chat_log"]
        self.count = 0
        self.last_disconnect = None
        self.lived = 0
        self.stop_at = None

    def session(self, vid: str):
        import youtube_chat as yt
        connected_at = time.time()
        self.log.info("chat connected to youtube video %s", vid)
        try:
            for rec in yt.live_messages(vid, lambda: self.stop_at is not None and time.time() >= self.stop_at):
                rec.pop("id", None)
                append_jsonl(self.out, rec)
                self.count += 1
                if rec["type"] == "submysterygift":
                    self.log.info("gift memberships from %s", rec["user"])
                if self.count % 5000 == 0:
                    self.log.info("%d chat messages saved", self.count)
            if self.stop_at is None or time.time() < self.stop_at:
                raise ConnectionError("chat closed (stream ended?)")
        finally:
            self.last_disconnect = time.time()
            self.lived = time.time() - connected_at

    def run(self, stop_at=None):
        import urllib.error

        import youtube_chat as yt
        from common import channel_url
        self.stop_at = stop_at
        backoff, offline_logged = 1, False
        while stop_at is None or time.time() < stop_at:
            try:
                vid = self.cfg["stream"].get("video_id") or yt.find_live_video(channel_url(self.cfg))
                # like Twitch's JOIN: tells the detector to warm up (or carry on after a blip)
                gap = None if self.last_disconnect is None else int((time.time() - self.last_disconnect) * 1000)
                append_jsonl(self.out, {"ts": int(time.time() * 1000), "type": "_connected",
                                        "user": "", "text": "", "gap_ms": gap})
                offline_logged = False
                self.session(vid)
            except yt.NotLive as e:
                if not offline_logged:
                    self.log.info("youtube channel offline (%s); checking every 60 s", e)
                    offline_logged = True
                time.sleep(60)
                continue
            except yt.ChatUnavailable as e:
                self.log.info("%s; checking again in 5 min", e)
                time.sleep(300)
                continue
            except (OSError, ConnectionError, ValueError, KeyError, urllib.error.URLError) as e:
                if self.lived > 60:
                    backoff = 1
                self.log.info("chat disconnected: %s — retrying in %ds", e, backoff)
                if stop_at and time.time() >= stop_at:
                    break
                time.sleep(backoff)
                backoff = min(backoff * 2, 120)


def make_reader(cfg, log):
    from common import platform
    return YouTubeChatReader(cfg, log) if platform(cfg) == "youtube" else ChatReader(cfg, log)


def main():
    import argparse
    import threading
    ap = argparse.ArgumentParser(description="Read Twitch or YouTube chat into chat.jsonl")
    ap.add_argument("--config")
    ap.add_argument("--channel", help="override the channel (for testing)")
    ap.add_argument("--seconds", type=float, help="stop after this many seconds (testing)")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.channel:
        cfg["stream"]["channel"] = args.channel
    log = setup_logging("chat", cfg)
    reader = make_reader(cfg, log)
    if args.seconds:
        t = threading.Thread(target=reader.run, daemon=True)
        t.start()
        t.join(args.seconds)
        log.info("test finished: %d messages saved", reader.count)
    else:
        reader.run()


if __name__ == "__main__":
    run_main(main, "chat")
