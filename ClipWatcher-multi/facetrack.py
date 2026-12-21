"""facetrack.py — keep the streamer in the webcam part of a short when the stream layout changes.

Streamers switch scenes mid-clip (browser, dashboard, full-screen cam, IRL camera), so
their webcam isn't always at the configured cam_box. Signals, measured every 0.5 s:

  room  : does the usual webcam spot (cam_box) still look like the streamer's room?
          (colour profile vs. a reference learned from their normal-layout clips)
  face  : faces anywhere in the frame whose surrounding webcam-shaped crop ALSO looks
          like the room -> the streamer's webcam moved there. game faces fail this
          (game scenery around them), so they're ignored.
  full  : does the WHOLE frame look like the room? -> IRL / full-camera stream.

track() returns
  None                                   usual layout for the whole clip (nothing to change)
  {"mode": "split", "sections": [(start, end|None, (x, y, w, h)), ...]}
  {"mode": "full", "cx": 0.45}           IRL clip: no split, a 9:16 crop of the whole
                                         frame centred on the streamer (cx = 0..1)
Boxes are fractions of the frame. Calibrated on Lacy's clips (see thresholds below).

Needs: pip install opencv-python-headless (numpy comes with it). Without it, AVAILABLE
is False and make_shorts.py falls back to the fixed cam_box.
"""
from __future__ import annotations

import json
from pathlib import Path

try:
    import cv2
    import numpy as np
    AVAILABLE = True
except ImportError:          # face tracking is optional
    AVAILABLE = False

STEP = 0.5            # seconds between looks
DET_W = 960           # detect on a 960-px-wide copy (fast, small webcams still found)
ROOM_MIN = 0.45       # usual spot still shows the room (normal clips 0.45-0.88, moved 0.25-0.35)
FACE_MIN = 0.50       # crop around a face looks like the room (streamer 0.56-0.79, others <= 0.45)
OVERRIDE_MIN = 0.60   # only a strong match elsewhere (seen twice+) overrules a room-looking usual spot
FULL_ROOM = 0.65      # whole frame looks like the room...
FULL_SHARE = 0.40     # ...in this share of looks -> IRL clip (IRL 58%, normal 5%, layout-change 8%)
CUT_SIM = 0.50        # consecutive whole-frame profiles less alike than this = scene cut
MIN_SECTION = 1.5     # shorter sections are merged into a neighbour
MIN_MOVED = 3.0       # a "webcam moved" stretch must last this long (shorter = false alarm)
BIG_FACE = 0.08       # face wider than this share of the frame = a real camera, not a small webcam
BIG_SHARE = 0.35      # ...seen in this share of looks while the usual spot is gone -> IRL clip
MIN_BIG_FOR_FULL = 0.05   # full-camera mode needs big faces in at least this share of looks
MAJORITY = 0.60           # one moved spot covering this share of the clip = the webcam just sits there
BIG_FULL_MIN = 0.45   # a big face only counts as the streamer if the whole frame looks like
                      # their room (full-screen webcam), not a game cutscene close-up

_cascade = None


def _detector():
    global _cascade
    if _cascade is None:
        _cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    return _cascade


def _faces(frame):
    """Faces as (x, y, w, h) fractions of the frame."""
    h, w = frame.shape[:2]
    s = DET_W / w
    small = cv2.resize(frame, (DET_W, int(h * s)))
    gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    found = _detector().detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(22, 22))
    return [(fx / DET_W, fy / small.shape[0], fw / DET_W, fh / small.shape[0]) for (fx, fy, fw, fh) in found]


def _profile(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
    return cv2.normalize(hist, hist).flatten()


def _sim(a, b) -> float:
    return float(cv2.compareHist(a.astype("float32"), b.astype("float32"), cv2.HISTCMP_CORREL))


def _crop(frame, box):
    h, w = frame.shape[:2]
    x, y, bw, bh = box
    return frame[int(y * h):max(int(y * h) + 2, int((y + bh) * h)),
                 int(x * w):max(int(x * w) + 2, int((x + bw) * w))]


def _inside(face, box) -> bool:
    fx, fy, fw, fh = face
    x, y, w, h = box
    cx, cy = fx + fw / 2, fy + fh / 2
    return x <= cx <= x + w and y <= cy <= y + h


def _samples(clip: Path, step=STEP, max_s=None):
    cap = cv2.VideoCapture(str(clip))
    fps = cap.get(cv2.CAP_PROP_FPS) or 60
    every = max(1, int(round(fps * step)))
    i = 0
    while True:
        if not cap.grab():
            break
        if i % every == 0:
            ok, frame = cap.retrieve()
            if ok:
                yield i / fps, frame
        i += 1
        if max_s and i / fps > max_s:
            break
    cap.release()


def face_box(face, ar_c: float):
    """A webcam-shaped crop (aspect ar_c in pixels, on a 16:9 frame) around a face."""
    fx, fy, fw, fh = face
    w = min(max(fw * 5.0, 0.12), 0.7)
    h = w * 16 / (9 * ar_c)
    if h > 0.95:
        h = 0.95
        w = h * 9 * ar_c / 16
    cx, cy = fx + fw / 2, fy + fh / 2
    x = min(max(cx - w / 2, 0.0), 1 - w)
    y = min(max(cy - h * 0.42, 0.0), 1 - h)
    return (round(x, 4), round(y, 4), round(w, 4), round(h, 4))


# ------------------------------------------------------------ reference ----
def reference(cam_box, clips: list[Path], store: Path | None = None):
    """Colour profile of the streamer's webcam picture (their room), taken from the usual
    spot in clips spread over the stream, only when a smallish face is there (so it is
    really the webcam). Cached as JSON in `store`."""
    if store and store.exists():
        try:
            return np.array(json.loads(store.read_text()), dtype="float32")
        except (ValueError, OSError):
            pass
    clips = sorted(clips)
    pick = clips[:: max(1, len(clips) // 12)][:12]
    profs = []
    for clip in pick:
        for t, frame in _samples(clip, step=5.0, max_s=60):
            if any(_inside(f, cam_box) and f[2] < 0.12 for f in _faces(frame)):
                profs.append(_profile(_crop(frame, cam_box)))
    if len(profs) < 5:
        return None
    ref = np.median(np.stack(profs), axis=0).astype("float32")
    if store:
        store.write_text(json.dumps(ref.tolist()))
    return ref


# --------------------------------------------------------------- tracking ----
def track(clip: Path, cam_box, ar_c: float, ref, log=None):
    if not AVAILABLE or ref is None:
        return None
    cam_box = tuple(cam_box)
    # "big" = real-camera-sized: bigger than a face that fits this streamer's webcam box,
    # and not inside the usual webcam spot (that's just their webcam face)
    big_min = max(BIG_FACE, cam_box[2] * 0.4)
    looks = []
    prev_prof = None
    for t, frame in _samples(clip):
        full_prof = _profile(frame)
        full = _sim(full_prof, ref)
        raw = _faces(frame)
        faces = []
        for f in raw:
            if f[2] >= big_min and full < BIG_FULL_MIN:
                continue        # big face but the frame isn't the room: a game cutscene face
            fb = face_box(f, ar_c)
            s = _sim(_profile(_crop(frame, fb)), ref)
            if s >= FACE_MIN:
                faces.append((s, f, fb))
        looks.append({
            "t": t,
            "room": _sim(_profile(_crop(frame, cam_box)), ref),
            "full": full,
            "cut": prev_prof is not None and _sim(prev_prof, full_prof) < CUT_SIM,
            "faces": faces,                                         # faces that look like the streamer's webcam
            "cam_faces": [f for f in raw if _inside(f, cam_box) and f[2] < 0.12],  # someone in the usual spot
            "big": [f for f in raw if f[2] >= big_min and not _inside(f, cam_box)],  # real-camera-sized faces
        })
        looks[-1]["in_cam"] = bool(looks[-1]["cam_faces"])
        prev_prof = full_prof
    n = len(looks)
    if n < 4:
        return None
    # usual spot OK? (median of 3 neighbours smooths single bad looks)
    for i, lk in enumerate(looks):
        win = [looks[j]["room"] for j in range(max(0, i - 1), min(n, i + 2))]
        lk["usual"] = sorted(win)[len(win) // 2] >= ROOM_MIN
    changed_share = sum(not lk["usual"] for lk in looks) / n
    full_share = sum(lk["full"] >= FULL_ROOM for lk in looks) / n
    big_share = sum(bool(lk["big"]) for lk in looks) / n

    # IRL / full-camera clip: no webcam box at all -> 9:16 crop of the whole frame.
    # Either the whole frame is the room (desk cam), or the usual spot is gone and a
    # real-camera-sized face keeps showing up (IRL outside, e.g. driving).
    small_cam_seen = any(f[2] < big_min for lk in looks for s, f, fb in lk["faces"])
    no_overlay = changed_share >= 0.95 and not small_cam_seen and not any(lk["in_cam"] for lk in looks)
    # (a camera clip always shows a real-camera-sized face now and then; scenery that
    # merely has the room's colours doesn't)
    if changed_share >= 0.5 and big_share >= MIN_BIG_FOR_FULL and (
            full_share >= FULL_SHARE or no_overlay or (changed_share >= 0.6 and big_share >= BIG_SHARE)):
        xs = [f[0] + f[2] / 2 for lk in looks for s, f, fb in lk["faces"]] or \
             [f[0] + f[2] / 2 for lk in looks for f in lk["big"]]
        cx = float(np.median(xs)) if xs else 0.5
        if log:
            log.info("IRL/full-camera clip %s: 9:16 crop centred at %.2f", clip.name, cx)
        return {"mode": "full", "cx": round(cx, 3)}
    if changed_share == 0:
        return None

    # sections: split where the usual/changed state flips or the scene cuts
    secs = []
    for lk in looks:
        if not secs or lk["usual"] != secs[-1]["usual"] or (lk["cut"] and not lk["usual"]):
            secs.append({"start": lk["t"], "usual": lk["usual"], "looks": []})
        secs[-1]["looks"].append(lk)
    for s in secs:
        found = [(sc, f) for lk in s["looks"] for sc, f, fb in lk["faces"]]
        if s["usual"]:
            # the usual spot looks like the room, but if nobody is in it while the
            # streamer's webcam shows up elsewhere (e.g. full-screen cam: its corner is
            # room too), it isn't the usual layout after all
            outside = [f for sc, f in found if not _inside(f, cam_box) and sc >= OVERRIDE_MIN]
            if _steady(outside, need=3) and not any(lk["in_cam"] for lk in s["looks"]):
                s["usual"] = False
            else:
                s["box"] = cam_box
                continue
        fulls = sorted(lk["full"] for lk in s["looks"])
        if fulls[len(fulls) // 2] >= BIG_FULL_MIN:
            # the whole frame is the room = full-screen webcam: the streamer is the big face
            found = [(sc, f) for sc, f in found if f[2] >= big_min]
        steady = _steady([f for sc, f in found], need=2)
        # a webcam that moved stays put; faces jumping around are game characters
        s["box"] = face_box(steady, ar_c) if steady else None
    # a short "moved" stretch with the usual layout on both sides is a false alarm
    # (flash of a menu, a quick camera bump); between other moved stretches it's real
    for i, s in enumerate(secs):
        dur = s["looks"][-1]["t"] + STEP - s["start"]
        before_ok = i == 0 or secs[i - 1]["usual"]
        after_ok = i == len(secs) - 1 or secs[i + 1]["usual"]
        if not s["usual"] and dur < MIN_MOVED and before_ok and after_ok:
            s["usual"], s["box"] = True, cam_box
    # ...and a short "usual" blip between two moved stretches is part of the move
    for i, s in enumerate(secs):
        dur = s["looks"][-1]["t"] + STEP - s["start"]
        if (s["usual"] and dur < MIN_MOVED and 0 < i < len(secs) - 1
                and not secs[i - 1]["usual"] and not secs[i + 1]["usual"]):
            s["usual"], s["box"] = False, None
    # the same moved spot on both sides of a "usual" stretch nobody was seen in = one move
    # (the webcam just sits partly over the configured spot, so the room test flickers)
    for i in range(1, len(secs) - 1):
        s, a, b = secs[i], secs[i - 1], secs[i + 1]
        if not (s["usual"] and not a["usual"] and not b["usual"] and a.get("box") and b.get("box")
                and _same(a["box"], b["box"])):
            continue
        # nobody seen in the usual spot, or whoever is there also sits inside the moved box
        # (the webcam overlaps the configured spot): it's all one move
        seen = [f for lk in s["looks"] for f in lk["cam_faces"]]
        if not seen or all(_inside(f, a["box"]) for f in seen):
            s["usual"], s["box"] = False, a["box"]
    # unspotted changed sections borrow the nearest spotted one (prev first, then next)
    for i, s in enumerate(secs):
        if s["box"] is None:
            for j in list(range(i - 1, -1, -1)) + list(range(i + 1, len(secs))):
                if secs[j]["box"] is not None and not secs[j]["usual"]:
                    s["box"] = secs[j]["box"]
                    break
            else:
                s["box"] = cam_box               # nothing better known: keep the usual crop
    # merge neighbours with the same/similar box, and tiny sections into the previous one
    merged = []
    for s in secs:
        end_t = s["looks"][-1]["t"] + STEP
        if merged and (_same(merged[-1]["box"], s["box"]) or end_t - s["start"] < MIN_SECTION):
            merged[-1]["end"] = end_t
            continue
        merged.append({"start": s["start"], "end": end_t, "box": s["box"]})
    if all(m["box"] == cam_box for m in merged):
        if changed_share >= 0.9 and big_share >= MIN_BIG_FOR_FULL:
            # usual spot gone nearly the whole clip and the webcam isn't anywhere else:
            # there is no webcam overlay, it's a camera clip (IRL, driving...)
            xs = [f[0] + f[2] / 2 for lk in looks for f in lk["big"]]
            cx = float(np.median(xs)) if xs else 0.5
            if log:
                log.info("no webcam overlay in %s: 9:16 crop centred at %.2f", clip.name, cx)
            return {"mode": "full", "cx": round(cx, 3)}
        return None
    # one moved spot covering most of the clip: the webcam simply sits there (configured
    # cam_box is out of date), so use it for the whole clip instead of flipping back and forth
    total = looks[-1]["t"] + STEP
    by_box = {}
    for m in merged:
        if m["box"] != cam_box:
            key = next((k for k in by_box if _same(k, m["box"])), tuple(m["box"]))
            by_box[key] = by_box.get(key, 0.0) + (m["end"] - m["start"])
    if by_box:
        top_box, top_t = max(by_box.items(), key=lambda kv: kv[1])
        moved_boxes = {k for k in by_box}
        if top_t >= MAJORITY * total and len(moved_boxes) == 1:
            merged = [{"start": 0.0, "end": total, "box": top_box}]
    out = []
    for i, m in enumerate(merged):
        start = 0.0 if i == 0 else round(m["start"], 2)
        end = None if i == len(merged) - 1 else round(merged[i + 1]["start"], 2)
        out.append((start, end, tuple(float(v) for v in m["box"])))
    if log:
        log.info("layout changes in %s: %s", clip.name,
                 ", ".join(f"{a:.1f}s {'usual' if b == cam_box else 'moved'}" for a, _, b in out))
    return {"mode": "split", "sections": out}


def _steady(faces, need=2, tol=0.06):
    """The face position seen again and again (median of the biggest group within `tol`
    of each other), or None if no position repeats `need` times and makes up 40%+ of sightings."""
    if len(faces) < need:
        return None
    centres = [(f[0] + f[2] / 2, f[1] + f[3] / 2) for f in faces]
    best = []
    for cx, cy in centres:
        group = [f for f, (x, y) in zip(faces, centres) if abs(x - cx) < tol and abs(y - cy) < tol]
        if len(group) > len(best):
            best = group
    if len(best) < need or len(best) < 0.4 * len(faces):
        return None
    return tuple(np.median(np.array(best), axis=0))


def _same(a, b, tol=0.06) -> bool:
    if a is None or b is None:
        return False
    if tuple(a) == tuple(b):
        return True
    return (abs((a[0] + a[2] / 2) - (b[0] + b[2] / 2)) < tol and abs((a[1] + a[3] / 2) - (b[1] + b[3] / 2)) < tol
            and abs(a[2] - b[2]) < tol)
