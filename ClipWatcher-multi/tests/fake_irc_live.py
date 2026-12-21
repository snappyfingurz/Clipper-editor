#!/usr/bin/env python3
"""Fake live Twitch chat for an offline end-to-end test: ~3 msgs/s of normal chat,
then 40 people laugh for 20 s starting BURST_AT seconds after connect."""
import random, socket, sys, threading, time
port, burst_at = int(sys.argv[1]), float(sys.argv[2])
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", port)); srv.listen()
def serve(c):
    f = c.makefile("rb"); [f.readline() for _ in range(3)]
    c.sendall(b":justinfan1!x@x JOIN #lacy\r\n")
    t0 = time.time(); r = random.Random(1)
    try:
        while True:
            now = time.time(); el = now - t0
            lines = []
            u = f"v{r.randrange(300)}"
            txt = r.choice(["lol", "W"]) if r.random() < .1 else r.choice(["what server", "nice car", "who is that"])
            lines.append((u, txt))
            if burst_at <= el < burst_at + 20:
                for _ in range(4):
                    lines.append((f"laugher{r.randrange(40)}", r.choice(["KEKW", "LMAOOO", "ICANT", "OMEGALUL"])))
            for u, txt in lines:
                c.sendall(f"@tmi-sent-ts={int(now*1000)};login={u} :{u}!{u}@{u} PRIVMSG #lacy :{txt}\r\n".encode())
            time.sleep(0.33)
    except OSError:
        pass
while True:
    c, _ = srv.accept(); threading.Thread(target=serve, args=(c,), daemon=True).start()
