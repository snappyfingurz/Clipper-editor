#!/usr/bin/env python3
"""Tiny fake Twitch IRC server for testing chat.py offline: serves 2 connections.
Each: welcome + JOIN, a PING, some messages (incl. a raid), then RECONNECT."""
import socket, sys, time
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", int(sys.argv[1]))); srv.listen()
for n in range(2):
    c, _ = srv.accept(); f = c.makefile("rb")
    got = [f.readline().decode().strip() for _ in range(3)]
    print("server got:", got, flush=True)
    nick = got[1].split()[1]
    c.sendall(f":{nick}!{nick}@{nick}.tmi.twitch.tv JOIN #lacy\r\nPING :tmi.twitch.tv\r\n".encode())
    print("client answered:", f.readline().decode().strip(), flush=True)
    ts = int(time.time() * 1000)
    for i in range(5):
        c.sendall(f"@display-name=U{i};tmi-sent-ts={ts+i};login=u{i} :u{i}!u{i}@u{i}.tmi.twitch.tv PRIVMSG #lacy :KEKW {i}\r\n".encode())
    c.sendall(f"@login=bigraid;msg-id=raid;tmi-sent-ts={ts+9} :tmi.twitch.tv USERNOTICE #lacy\r\n".encode())
    c.sendall(b":tmi.twitch.tv RECONNECT\r\n"); time.sleep(0.3); c.close()
