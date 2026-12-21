"""transcribe.py: spoken-word captions for a clip, printed as JSON.

    python transcribe.py <video> [base|small|tiny] [words per line]

Run as its own short-lived process by app.py, so Whisper's memory is given back to
Windows as soon as the captions are done (this PC has very little to spare).
"""
from __future__ import annotations

import os
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")       # the fast downloader runs out of memory on this PC
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")    # numpy reserves ~30 MB per CPU thread otherwise (600+ MB here)
os.environ.setdefault("CT2_USE_MKL", "0")              # Intel MKL grabs more memory than this PC can spare

import json
import subprocess
import sys


def main():
    video, size = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "base"
    max_words = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    import imageio_ffmpeg
    import numpy as np
    from faster_whisper import WhisperModel
    # decode with ffmpeg ourselves: 16 kHz mono float (faster-whisper's own decoder clashes with new PyAV)
    raw = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-i", video, "-vn", "-ac", "1",
                          "-ar", "16000", "-f", "f32le", "-"], capture_output=True).stdout
    model = WhisperModel(size, device="cpu", compute_type="int8")
    segs, _ = model.transcribe(np.frombuffer(raw, np.float32), word_timestamps=True, vad_filter=True)
    caps, cur = [], []

    def line(ws):
        # [start, end, text, words Whisper wasn't sure about (shown for checking in the editor)]
        low = [w.word.strip(" .,!?\"'") for w in ws if getattr(w, "probability", 1.0) < 0.6]
        return (round(ws[0].start, 2), round(ws[-1].end, 2), "".join(x.word for x in ws).strip(), [x for x in low if x])

    for seg in segs:
        for w in seg.words or []:
            cur.append(w)
            if len(cur) >= max_words or w.word.strip()[-1:] in ".!?," or (w.end - cur[0].start) > 1.8:
                caps.append(line(cur))
                cur = []
        if cur:
            caps.append(line(cur))
            cur = []
    sys.stdout.buffer.write(json.dumps(caps, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
