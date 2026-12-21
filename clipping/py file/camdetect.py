"""camdetect.py: find where the streamer's webcam and the gameplay are in a clip.

    python camdetect.py <video> [debug.png]     ->  prints JSON (see detect())

How it works, on 12 frames spread over the clip (shrunk to 640 px wide):
  1. content : the part of the frame that isn't black letterbox bars.
  2. edges   : a webcam is pasted on top of the game, so its sides are long straight lines
               that stay in the same place in every frame. Those "persistent" edges are
               measured per pixel, and the long straight runs of them become candidate sides.
  3. box     : every rectangle made of four candidate sides (or the frame's edge) is scored:
               how fully its sides are covered + a face seen inside it in many frames (the
               streamer sits still; game characters move about) + sitting in a corner + a
               still room inside it. The best one is the webcam.
  4. game    : the gameplay crop height / centre that skips the letterbox bars.

Runs in its own process from app.py (memory goes back to Windows afterwards).
Needs opencv-python-headless 4.x (+ numpy).
"""
from __future__ import annotations

import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import json
import re
import subprocess
import sys

import cv2
import numpy as np

cv2.setNumThreads(1)      # this PC is short on memory
W = 640                   # analysis width
N_FRAMES = 12
EDGE = 14                 # brightness step that counts as an edge (0..255)
PERSIST = 0.5             # ...in at least this share of the frames


def ffmpeg_exe() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def duration(path: str) -> float:
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 30.0


def frames(path: str) -> list[np.ndarray]:
    dur = duration(path)
    out = []
    for i in range(N_FRAMES):
        t = dur * (0.04 + 0.92 * i / (N_FRAMES - 1))
        r = subprocess.run([ffmpeg_exe(), "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                            "-vf", f"scale={W}:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
                           capture_output=True)
        if r.stdout:
            img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
    return out


def content_box(grays: np.ndarray) -> tuple[int, int, int, int]:
    """(x0, y0, x1, y1) of the non-black part (letterbox / pillarbox bars cut off)."""
    bright = grays.max(axis=0) > 28                    # lit in at least one frame
    rows = np.where(bright.mean(axis=1) > 0.05)[0]
    cols = np.where(bright.mean(axis=0) > 0.05)[0]
    h, w = bright.shape
    if not len(rows) or not len(cols):
        return 0, 0, w, h
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def face_clusters(imgs: list[np.ndarray]) -> list[tuple[tuple[float, float, float, float], int]]:
    """Faces grouped by where they are: [((x, y, w, h) in px, number of frames seen), ...]."""
    casc = [cv2.CascadeClassifier(cv2.data.haarcascades + n)
            for n in ("haarcascade_frontalface_default.xml", "haarcascade_frontalface_alt2.xml",
                      "haarcascade_profileface.xml")]
    hits = []                                          # (frame, x, y, w, h)
    for fi, img in enumerate(imgs):
        g = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        mn = max(14, img.shape[1] // 45)
        for k, c in enumerate(casc):
            found = [tuple(f) for f in c.detectMultiScale(g, 1.1, 5, minSize=(mn, mn))]
            if k == 2:                                 # profile faces: both directions
                found += [(g.shape[1] - x - w, y, w, h)
                          for x, y, w, h in c.detectMultiScale(cv2.flip(g, 1), 1.1, 5, minSize=(mn, mn))]
            hits += [(fi, *map(float, f)) for f in found]
    clusters, used = [], set()
    for i, (_, x, y, w, h) in sorted(enumerate(hits), key=lambda e: -e[1][3]):
        if i in used:
            continue
        cx, cy = x + w / 2, y + h / 2
        near = [j for j, hh in enumerate(hits) if j not in used and 0.5 < hh[3] / w < 2
                and abs(hh[1] + hh[3] / 2 - cx) < w * 0.8 and abs(hh[2] + hh[4] / 2 - cy) < h * 0.8]
        used.update(near)
        m = np.median(np.array([hits[j][1:] for j in near]), axis=0)
        clusters.append((tuple(map(float, m)), len({hits[j][0] for j in near})))
    return sorted(clusters, key=lambda c: -c[1])


def persistent_edges(grays: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per pixel: is there a vertical (on_v) / horizontal (on_h) edge in most frames?"""
    g = grays.astype(np.float32)
    dx = np.abs(np.diff(g, axis=2, append=g[:, :, -1:]))
    dy = np.abs(np.diff(g, axis=1, append=g[:, -1:, :]))
    pv, ph = (dx > EDGE).mean(axis=0), (dy > EDGE).mean(axis=0)
    # let a line wobble by a pixel (scaling blur, compression): max over neighbours
    pv = np.maximum.reduce([pv, np.roll(pv, 1, 1), np.roll(pv, -1, 1)])
    ph = np.maximum.reduce([ph, np.roll(ph, 1, 0), np.roll(ph, -1, 0)])
    return pv >= PERSIST, ph >= PERSIST


def runs(line: np.ndarray, min_len: int, gap: int = 3) -> list[tuple[int, int]]:
    """Long stretches of True in a 1-D array (small gaps allowed): [(start, end), ...]."""
    idx = np.where(line)[0]
    if not len(idx):
        return []
    out, a, prev = [], idx[0], idx[0]
    for i in idx[1:]:
        if i - prev > gap:
            if prev - a >= min_len:
                out.append((int(a), int(prev) + 1))
            a = i
        prev = i
    if prev - a >= min_len:
        out.append((int(a), int(prev) + 1))
    return out


def find_cam(on_v, on_h, content, faces, still):
    """Best webcam rectangle (x0, y0, x1, y1) in px and its score."""
    x0c, y0c, x1c, y1c = content
    cw, chh = x1c - x0c, y1c - y0c
    cv_ = np.vstack([np.zeros((1, on_v.shape[1])), np.cumsum(on_v, axis=0)])   # down each column
    ch_ = np.hstack([np.zeros((on_h.shape[0], 1)), np.cumsum(on_h, axis=1)])   # along each row

    # candidate sides: columns / rows with a long straight persistent run, plus the content edges
    cols = {x0c: chh, x1c: chh}
    for c in range(x0c + 2, x1c - 2):
        r = runs(on_v[y0c:y1c, c], int(chh * 0.08))
        if r:
            cols[c] = max(b - a for a, b in r)
    rows = {y0c: cw, y1c: cw}
    for rr in range(y0c + 2, y1c - 2):
        r = runs(on_h[rr, x0c:x1c], int(cw * 0.06))
        if r:
            rows[rr] = max(b - a for a, b in r)

    def strongest(d, k):
        picked = []
        for v, _ in sorted(d.items(), key=lambda e: -e[1]):
            if all(abs(v - p) > 3 for p in picked):
                picked.append(v)
            if len(picked) >= k:
                break
        return sorted(picked)
    Cs, Rs = strongest(cols, 24), strongest(rows, 24)
    is_edge_c = lambda c: c <= x0c + 1 or c >= x1c - 2
    is_edge_r = lambda r: r <= y0c + 1 or r >= y1c - 2

    def vcov(c, a, b):
        if is_edge_c(c):
            return 1.0
        c = min(c, on_v.shape[1] - 1)
        return (cv_[b, c] - cv_[a, c]) / max(1, b - a)

    def hcov(r, a, b):
        if is_edge_r(r):
            return 1.0
        r = min(r, on_h.shape[0] - 1)
        return (ch_[r, b] - ch_[r, a]) / max(1, b - a)

    still_mean = still[y0c:y1c, x0c:x1c].mean() + 1e-6
    n_frames = max([n for _, n in faces] + [1])
    best, best_s = None, 0.0
    for i, L in enumerate(Cs):
        for R in Cs[i + 1:]:
            if R - L < cw * 0.08 or R - L > cw * 0.7:
                continue
            for j, T in enumerate(Rs):
                for B in Rs[j + 1:]:
                    if B - T < chh * 0.08 or B - T > chh * 0.8:
                        continue
                    area = (R - L) * (B - T) / (cw * chh)
                    if not 0.012 < area < 0.45 or not 0.5 < (R - L) / (B - T) < 3.2:
                        continue
                    real = (not is_edge_c(L)) + (not is_edge_c(R)) + (not is_edge_r(T)) + (not is_edge_r(B))
                    if real < 2:
                        continue
                    sides = (vcov(L, T, B), vcov(R, T, B), hcov(T, L, R), hcov(B, L, R))
                    if min(sides) < 0.55:
                        continue
                    s = sum(sides) / 4
                    # a face that stays inside it (the streamer), the bigger share of frames the better
                    for (fx, fy, fw, fh), n in faces:
                        if L <= fx + fw / 2 <= R and T <= fy + fh / 2 <= B and fw * fh > (R - L) * (B - T) * 0.005:
                            s += 0.45 * n / n_frames
                            break
                    if (is_edge_c(L) or is_edge_c(R)) and (is_edge_r(T) or is_edge_r(B)):
                        s += 0.1                            # webcams usually sit in a corner
                    s += 0.15 * min(1.0, still[T:B, L:R].mean() / still_mean - 1) if still[T:B, L:R].mean() > still_mean else 0
                    s += 0.03 * min(area, 0.15) / 0.15       # tie-break: the outer border
                    if s > best_s:
                        best, best_s = (L, T, R, B), s
    return best, best_s


def detect(path: str, debug: str | None = None) -> dict:
    """{"w", "h", "content": [x, y, w, h], "face": [x, y, w, h] | None, "cam": [x, y, w, h] | None,
        "score", "game_y", "game_h"}   boxes as shares of the frame (0..1)."""
    imgs = frames(path)
    if len(imgs) < 3:
        raise RuntimeError("couldn't read frames from the video")
    h, w = imgs[0].shape[:2]
    grays = np.stack([cv2.cvtColor(i, cv2.COLOR_BGR2GRAY) for i in imgs])
    content = content_box(grays)
    faces = [f for f in face_clusters(imgs) if f[1] >= 2]
    on_v, on_h = persistent_edges(grays)
    # "still": how unchanged each spot is between frames (a room vs. moving gameplay), blurred
    still = 1.0 / (1.0 + cv2.blur(np.abs(np.diff(grays.astype(np.float32), axis=0)).mean(axis=0), (9, 9)))
    box, score = find_cam(on_v, on_h, content, faces, still)
    face = None
    if box:
        L, T, R, B = box
        inside = [f for f in faces if L <= f[0][0] + f[0][2] / 2 <= R and T <= f[0][1] + f[0][3] / 2 <= B]
        face = inside[0][0] if inside else None
    elif faces and faces[0][1] >= max(3, len(imgs) // 3):
        # no clear border: a webcam-shaped area around the face seen most
        (fx, fy, fw, fh), _ = faces[0]
        face = (fx, fy, fw, fh)
        bw, bh = fw * 3.2, fh * 3.0
        L = max(content[0], fx + fw / 2 - bw / 2); T = max(content[1], fy - fh * 0.9)
        R = min(content[2], L + bw); B = min(content[3], T + bh)
        box, score = (L, T, R, B), 0.0
    x0c, y0c, x1c, y1c = content
    res = {"w": w, "h": h,
           "content": [x0c / w, y0c / h, (x1c - x0c) / w, (y1c - y0c) / h],
           "face": [face[0] / w, face[1] / h, face[2] / w, face[3] / h] if face else None,
           "cam": None, "score": round(float(score), 3),
           "game_y": ((y0c + y1c) / 2) / h, "game_h": (y1c - y0c) / h}
    if box:
        L, T, R, B = box
        res["cam"] = [L / w, T / h, (R - L) / w, (B - T) / h]
    if debug:
        img = imgs[len(imgs) // 2].copy()
        cv2.rectangle(img, (x0c, y0c), (x1c - 1, y1c - 1), (255, 255, 0), 1)
        for (fx, fy, fw, fh), n in faces:
            cv2.rectangle(img, (int(fx), int(fy)), (int(fx + fw), int(fy + fh)), (0, 255, 255), 1)
            cv2.putText(img, str(n), (int(fx), int(fy) - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
        if box:
            cv2.rectangle(img, (int(box[0]), int(box[1])), (int(box[2]), int(box[3])), (0, 0, 255), 2)
        edges = ((on_v | on_h) * 255).astype(np.uint8)
        cv2.imwrite(debug, np.vstack([img, cv2.cvtColor(edges, cv2.COLOR_GRAY2BGR)]))
    return res


if __name__ == "__main__":
    print(json.dumps(detect(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)))
