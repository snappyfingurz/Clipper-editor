"""sound_events.py — what KIND of sound is in the stream, second by second.

Loudness alone can't tell the streamer screaming from a game explosion. This runs a small
pretrained sound classifier (CED-tiny, trained on Google's AudioSet: 527 sound classes)
and reports, for every second, how likely it holds:
    laugh   Laughter, Giggle, Belly laugh, Chuckle, Snicker
    scream  Screaming, Shout, Yell, Battle cry
    cheer   Cheering, Applause, Crowd
    music   Music (a NEGATIVE signal: copyrighted music gets shorts muted or removed)

Needs: numpy + onnxruntime (python -m pip install numpy onnxruntime) and the model folder
(setup.ps1 downloads it to tools\\sound-model). The model's audio features are computed
here with numpy, exactly as the model's authors do (Kaldi-style 64-band mel spectrum).

    python sound_events.py some_clip.mp4          # print the sounds, second by second
"""
from __future__ import annotations

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # numpy reserves memory per CPU thread otherwise
os.environ.setdefault("OMP_NUM_THREADS", "2")

import csv
import subprocess
from functools import lru_cache
from pathlib import Path

SR = 16000
GROUPS = {
    "laugh": ["Laughter", "Giggle", "Belly laugh", "Chuckle, chortle", "Snicker", "Baby laughter"],
    "scream": ["Screaming", "Shout", "Yell", "Battle cry", "Children shouting"],
    "cheer": ["Cheering", "Applause", "Crowd"],
    "music": ["Music"],
}


def available(cfg: dict) -> str | None:
    """None if the sound classifier can run, else what's missing (in plain words)."""
    import importlib.util
    for mod, pip in (("numpy", "numpy"), ("onnxruntime", "onnxruntime")):
        if importlib.util.find_spec(mod) is None:
            return f"{pip} is not installed (python -m pip install numpy onnxruntime)"
    if not model_file(cfg):
        return f"sound model not found in {model_dir(cfg)} (run setup.ps1)"
    return None


def model_dir(cfg: dict) -> Path:
    from common import ROOT
    p = Path(cfg.get("events", {}).get("sound_model", "tools/sound-model"))
    return p if p.is_absolute() else ROOT / p


def model_file(cfg: dict) -> Path | None:
    d = model_dir(cfg)
    for name in ("model.int8.onnx", "model.onnx"):
        hits = sorted(d.rglob(name)) if d.exists() else []
        if hits:
            return hits[0]
    return None


# ------------------------------------------------------------- features ----
@lru_cache(maxsize=1)
def _mel_bank():
    """Kaldi mel filterbank: 64 bins, 0-8000 Hz, 512-point FFT (256 bins, Nyquist left out)."""
    import numpy as np
    n_fft, bins, lo, hi = 512, 64, 0.0, SR / 2
    mel = lambda f: 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)  # noqa: E731
    m_lo, m_hi = mel(lo), mel(hi)
    delta = (m_hi - m_lo) / (bins + 1)
    fft_mel = mel(np.arange(n_fft // 2) * SR / n_fft)
    bank = np.zeros((bins, n_fft // 2), dtype=np.float64)
    for b in range(bins):
        left, center, right = m_lo + b * delta, m_lo + (b + 1) * delta, m_lo + (b + 2) * delta
        up = (fft_mel > left) & (fft_mel <= center)
        down = (fft_mel > center) & (fft_mel < right)
        bank[b, up] = (fft_mel[up] - left) / (center - left)
        bank[b, down] = (right - fft_mel[down]) / (right - center)
    return bank


def features(wave):
    """float32 mono 16 kHz audio in [-1, 1] -> (64, frames) dB mel features, one frame per 10 ms.
    Same as kaldi-native-fbank with the CED settings: 32 ms periodic-Hann frames, 10 ms shift,
    snip_edges=False (centred frames, edges reflected), no dither/pre-emphasis/DC removal,
    power spectrum, 64 mel bins 0-8 kHz, then 10*log10(max(x, 1e-10))."""
    import numpy as np
    x = np.asarray(wave, dtype=np.float32)
    n, flen, shift = len(x), 512, 160
    frames = (n + shift // 2) // shift
    out = np.zeros((64, max(0, frames)), dtype=np.float32)
    if frames <= 0:
        return out
    win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(flen) / flen)).astype(np.float32)
    bank = _mel_bank().T.astype(np.float32)                # (256, 64)
    offs = np.arange(flen, dtype=np.int32)[None, :]
    for f0 in range(0, frames, 1000):                      # 10 s at a time: memory stays small
        f1 = min(frames, f0 + 1000)
        starts = np.arange(f0, f1, dtype=np.int32) * shift + shift // 2 - flen // 2
        idx = starts[:, None] + offs
        idx = np.where(idx < 0, -idx - 1, idx)             # reflect at the start
        idx = np.where(idx >= n, 2 * n - 1 - idx, idx)     # ...and at the end
        np.clip(idx, 0, n - 1, out=idx)
        spec = np.fft.rfft(x[idx] * win, n=512, axis=1)
        power = (spec.real ** 2 + spec.imag ** 2)[:, :256].astype(np.float32)
        out[:, f0:f1] = (10.0 * np.log10(np.maximum(power @ bank, 1e-10))).T
    return out


# ---------------------------------------------------------------- model ----
class SoundTagger:
    def __init__(self, cfg: dict):
        import numpy as np
        import onnxruntime as ort
        path = model_file(cfg)
        if not path:
            raise FileNotFoundError(f"sound model not found in {model_dir(cfg)}")
        so = ort.SessionOptions()
        so.intra_op_num_threads = int(cfg.get("events", {}).get("threads", 2))
        so.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])
        labels = {}
        with open(path.parent / "class_labels_indices.csv", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                labels[row["display_name"]] = int(row["index"])
        self.labels = labels
        self.groups = {g: [labels[n] for n in names if n in labels] for g, names in GROUPS.items()}
        self.np = np

    def per_second(self, wave, window: float = 2.0, batch: int = 32) -> list[dict]:
        """[{laugh, scream, cheer, music}] for each second: the model looks at a `window`-second
        stretch centred on that second (sounds need context) and gives class probabilities."""
        np = self.np
        feats = features(wave)
        total = feats.shape[1] // 100                       # whole seconds
        w = int(window * 100)
        if total == 0:
            return []
        pad = np.pad(feats, ((0, 0), (w // 2, w)), mode="edge")
        out = []
        for s0 in range(0, total, batch):
            ss = range(s0, min(total, s0 + batch))
            x = np.stack([pad[:, s * 100 + 50: s * 100 + 50 + w] for s in ss])   # centred windows
            probs = self.sess.run(None, {"feats": x})[0]
            for p in probs:
                out.append({g: round(float(p[ix].max()), 3) if ix else 0.0 for g, ix in self.groups.items()})
        return out


@lru_cache(maxsize=1)
def _tagger_for(model_path: str, threads: int):
    return SoundTagger({"events": {"sound_model": model_path, "threads": threads}})


def tagger(cfg: dict) -> SoundTagger:
    """One model per process (loading takes a moment)."""
    return _tagger_for(str(model_dir(cfg)), int(cfg.get("events", {}).get("threads", 2)))


# ---------------------------------------------------------------- audio ----
def load_audio(ffmpeg: str, src: str, start: float | None = None, dur: float | None = None,
               headers: list[str] | None = None):
    """Any video/audio (file or URL) -> float32 mono 16 kHz numpy array."""
    import numpy as np
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *(headers or [])]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    cmd += ["-i", src]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    # never wait forever on a stalled download: generous, but bounded
    limit = 120 + 3 * dur if dur is not None else 3600
    r = subprocess.run(cmd, capture_output=True, timeout=limit)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg audio: {r.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(r.stdout, dtype=np.float32)


def analyze(cfg: dict, src: str, start: float | None = None, dur: float | None = None,
            headers: list[str] | None = None) -> list[dict]:
    """Per-second sound classes for a file / URL (optionally a part of it)."""
    return tagger(cfg).per_second(load_audio(cfg["tools"]["ffmpeg"], src, start, dur, headers))


if __name__ == "__main__":
    import sys

    from common import load_config
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cfg = load_config()
    why = available(cfg)
    if why:
        sys.exit(why)
    for s, d in enumerate(analyze(cfg, sys.argv[1])):
        top = max(d, key=d.get)
        print(f"{s:5d}s  " + "  ".join(f"{k} {v:.2f}" for k, v in d.items()) + f"   <- {top}" * (d[top] > 0.3))
