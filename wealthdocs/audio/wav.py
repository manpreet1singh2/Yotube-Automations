"""Small numpy helpers: WAV I/O, resampling, level normalisation, silence-based splitting."""
from __future__ import annotations

import wave
from pathlib import Path
from typing import List, Sequence, Tuple

import numpy as np

SR = 48000


def write_wav(path: Path, samples: np.ndarray, sr: int = SR) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.clip(samples, -1.0, 1.0)
    pcm = (data * 32767.0).astype("<i2")
    tmp = path.with_suffix(path.suffix + ".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    tmp.replace(path)


def read_wav(path: Path) -> Tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("only 16-bit WAV supported: %s" % path)
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def pcm16_to_float(raw: bytes) -> np.ndarray:
    return np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


def resample(x: np.ndarray, sr_in: int, sr_out: int = SR) -> np.ndarray:
    """Band-limited resampling (FFT method) with edge padding to avoid wrap-around ringing."""
    if sr_in == sr_out or len(x) == 0:
        return x.astype(np.float32)
    pad = int(0.05 * sr_in)
    xp = np.concatenate([x[:pad][::-1], x, x[-pad:][::-1]]) if len(x) > pad else x
    n_out = int(round(len(xp) * sr_out / sr_in))
    spec = np.fft.rfft(xp.astype(np.float64))
    n_bins_out = n_out // 2 + 1
    new = np.zeros(n_bins_out, dtype=np.complex128)
    m = min(len(spec), n_bins_out)
    new[:m] = spec[:m]
    y = np.fft.irfft(new, n_out) * (n_out / len(xp))
    cut = int(round(pad * sr_out / sr_in))
    if len(x) > pad:
        y = y[cut: len(y) - cut]
    return y.astype(np.float32)


def silence(seconds: float, sr: int = SR) -> np.ndarray:
    return np.zeros(int(round(seconds * sr)), dtype=np.float32)


def rms_db(x: np.ndarray) -> float:
    if len(x) == 0:
        return -120.0
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x, dtype=np.float64))) + 1e-9))


def speech_rms_db(x: np.ndarray, sr: int = SR) -> float:
    """RMS over the active (non-silent) 50 ms frames only."""
    frame = int(0.05 * sr)
    n = len(x) // frame
    if n == 0:
        return rms_db(x)
    frames = x[: n * frame].reshape(n, frame)
    e = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))
    active = e > max(e.max() * 0.1, 1e-4)
    if not active.any():
        return rms_db(x)
    return float(20 * np.log10(np.sqrt(np.mean(np.square(e[active]))) + 1e-9))


def normalise_level(x: np.ndarray, target_db: float = -20.0, peak: float = 0.95, sr: int = SR) -> np.ndarray:
    """Gain so speech RMS is target_db, capped so the peak stays under `peak`. No clipping."""
    if len(x) == 0 or float(np.max(np.abs(x))) < 1e-5:
        return x
    gain = 10 ** ((target_db - speech_rms_db(x, sr)) / 20)
    gain = min(gain, peak / float(np.max(np.abs(x))))
    return (x * gain).astype(np.float32)


def fade_edges(x: np.ndarray, ms: float = 8.0, sr: int = SR) -> np.ndarray:
    n = min(int(ms / 1000 * sr), len(x) // 2)
    if n <= 0:
        return x
    x = x.copy()
    ramp = np.linspace(0, 1, n, dtype=np.float32)
    x[:n] *= ramp
    x[-n:] *= ramp[::-1]
    return x


def energy_envelope(x: np.ndarray, sr: int = SR, hop_ms: float = 10.0, smooth_ms: float = 120.0) -> np.ndarray:
    hop = max(1, int(hop_ms / 1000 * sr))
    n = len(x) // hop
    if n == 0:
        return np.zeros(1)
    e = np.sqrt(np.mean(np.square(x[: n * hop].reshape(n, hop), dtype=np.float64), axis=1))
    k = max(1, int(smooth_ms / hop_ms))
    return np.convolve(e, np.ones(k) / k, mode="same")


def split_points(x: np.ndarray, weights: Sequence[float], sr: int = SR, search: float = 0.4) -> List[int]:
    """Cut points (sample indexes, len(weights)-1 of them) for audio containing several consecutive
    utterances whose lengths are roughly proportional to `weights` (e.g. character counts).

    Each cut starts at the proportional guess and snaps to the quietest spot within +/- `search` of the
    neighbouring utterance lengths, preferring the point closest to the guess among near-equal minima.
    """
    total = float(sum(weights))
    n = len(x)
    env = energy_envelope(x, sr)
    hop = max(1, int(0.010 * sr))
    cuts: List[int] = []
    acc = 0.0
    prev = 0
    for i in range(len(weights) - 1):
        acc += weights[i]
        guess = int(n * acc / total)
        span = min(weights[i], weights[i + 1]) / total * n
        half = max(int(span * search), int(0.15 * sr))
        lo = max(prev + int(0.2 * sr), guess - half)
        hi = min(n - int(0.2 * sr), guess + half)
        if hi <= lo:
            cuts.append(min(max(guess, prev + 1), n - 1))
            prev = cuts[-1]
            continue
        seg = env[lo // hop: hi // hop + 1]
        if len(seg) == 0:
            cuts.append(guess)
            prev = guess
            continue
        floor = seg.min()
        thresh = floor + max(floor * 0.5, 0.002)
        cand = np.nonzero(seg <= thresh)[0]
        target = (guess - lo) // hop
        best = cand[np.argmin(np.abs(cand - target))]
        cut = lo + int(best) * hop
        # centre the cut inside the quiet run that contains it
        a = b = int(best)
        while a > 0 and seg[a - 1] <= thresh:
            a -= 1
        while b < len(seg) - 1 and seg[b + 1] <= thresh:
            b += 1
        cut = lo + ((a + b) // 2) * hop
        cuts.append(cut)
        prev = cut
    return cuts


def trim_silence(x: np.ndarray, sr: int = SR, keep: float = 0.08, thresh_db: float = -45.0) -> np.ndarray:
    """Trim leading/trailing near-silence, leaving `keep` seconds."""
    a, b = speech_bounds(x, sr, keep, thresh_db)
    return x[a:b]


def speech_bounds(x: np.ndarray, sr: int = SR, keep: float = 0.08, thresh_db: float = -45.0) -> Tuple[int, int]:
    if len(x) == 0:
        return 0, 0
    env = energy_envelope(x, sr, hop_ms=10, smooth_ms=30)
    thr = 10 ** (thresh_db / 20)
    idx = np.nonzero(env > thr)[0]
    if len(idx) == 0:
        return 0, len(x)
    hop = int(0.010 * sr)
    a = max(0, idx[0] * hop - int(keep * sr))
    b = min(len(x), (idx[-1] + 1) * hop + int(keep * sr))
    return a, b


def find_gaps(x: np.ndarray, sr: int = SR, min_len: float = 0.15, thresh_db: float = -42.0):
    """Quiet runs as (start_sample, end_sample) using a 10 ms hop envelope."""
    hop = max(1, int(0.010 * sr))
    env = energy_envelope(x, sr, hop_ms=10, smooth_ms=30)
    quiet = env < 10 ** (thresh_db / 20)
    gaps, i, n = [], 0, len(quiet)
    while i < n:
        if quiet[i]:
            j = i
            while j < n and quiet[j]:
                j += 1
            if (j - i) * hop >= min_len * sr:
                gaps.append((i * hop, j * hop))
            i = j
        else:
            i += 1
    return gaps


def align_boundaries(x: np.ndarray, weights: Sequence[float], sr: int = SR) -> List[int]:
    """Cut points between len(weights) consecutive utterances (e.g. sentences, weights = character counts).

    Candidates are the quiet gaps. All boundaries are chosen jointly (dynamic programming) so that the amount of
    *speech* before each boundary matches the character proportion, preferring longer gaps, so an early error
    cannot shift later boundaries. Falls back to `split_points` when there are too few gaps.
    """
    k = len(weights) - 1
    if k <= 0:
        return []
    gaps = [g for g in find_gaps(x, sr) if g[0] > 0.1 * sr and g[1] < len(x) - 0.1 * sr]
    if len(gaps) < k:
        return split_points(x, weights, sr)
    total_w = float(sum(weights))
    # speech time before each gap
    quiet_before, acc = [], 0
    for a, b in gaps:
        quiet_before.append(acc)
        acc += b - a
    voiced_total = (len(x) - acc) / float(sr)
    vb = [(g[0] - quiet_before[i]) / float(sr) for i, g in enumerate(gaps)]
    glen = [(g[1] - g[0]) / float(sr) for g in gaps]
    exp, c = [], 0.0
    for w in weights[:-1]:
        c += w
        exp.append(voiced_total * c / total_w)
    m = len(gaps)
    INF = 1e18
    cost = [[INF] * m for _ in range(k)]
    back = [[-1] * m for _ in range(k)]
    for j in range(m):
        cost[0][j] = ((vb[j] - exp[0]) / 1.5) ** 2 - min(glen[j], 1.5)
    for i in range(1, k):
        best, best_j = INF, -1
        for j in range(m):
            if j > 0 and cost[i - 1][j - 1] < best:
                best, best_j = cost[i - 1][j - 1], j - 1
            if best_j >= 0:
                cost[i][j] = best + ((vb[j] - exp[i]) / 1.5) ** 2 - min(glen[j], 1.5)
                back[i][j] = best_j
    j = min(range(m), key=lambda t: cost[k - 1][t])
    chosen = [j]
    for i in range(k - 1, 0, -1):
        j = back[i][j]
        chosen.append(j)
    chosen.reverse()
    return [(gaps[j][0] + gaps[j][1]) // 2 for j in chosen]
