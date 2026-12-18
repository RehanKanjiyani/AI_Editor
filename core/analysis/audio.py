from __future__ import annotations
'''Audio measurements with FFmpeg decoding and plain Python (no numpy, no GPU).

`approx_*` values come from our own RMS maths over an 8 kHz mono decode; `lufs`/`true_peak_dbtp` come from
FFmpeg's ebur128 filter when it is available. Speech/music/mix balance cannot be judged from these numbers
alone; the callers say so rather than guessing.
'''
import array, math, re, subprocess
from pathlib import Path
from typing import Any
from core.analysis.signals import AnalysisError

RATE = 8000


def _db(x: float) -> float:
    return -120.0 if x <= 0 else max(-120.0, 20.0 * math.log10(x))


def decode_mono(path: str | Path, ffmpeg: str, start: float = 0.0, duration: float | None = None, timeout: float = 600.0) -> array.array:
    cmd = [ffmpeg, "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnalysisError(f"ffmpeg audio decode failed: {exc}") from None
    if out.returncode != 0 and not out.stdout:
        raise AnalysisError(f"ffmpeg could not decode audio: {out.stderr.decode('utf-8', 'replace')[:300]}")
    a = array.array("h")
    a.frombytes(out.stdout[: len(out.stdout) // 2 * 2])
    return a


def loudness(path: str | Path, ffmpeg: str, timeout: float = 600.0) -> dict[str, float | None]:
    '''Integrated loudness (LUFS) and true peak from FFmpeg's ebur128 filter, when present.'''
    try:
        r = subprocess.run([ffmpeg, "-v", "info", "-nostats", "-i", str(path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {"lufs": None, "true_peak_dbtp": None}
    tail = r.stderr[r.stderr.rfind("Summary:"):] if "Summary:" in r.stderr else ""
    li = re.search(r"I:\s+(-?\d+(?:\.\d+)?)\s+LUFS", tail)
    pk = re.search(r"Peak:\s+(-?\d+(?:\.\d+)?)\s+dBFS", tail)
    return {"lufs": float(li.group(1)) if li else None, "true_peak_dbtp": float(pk.group(1)) if pk else None}


def analyze_samples(samples: array.array, window: float = 0.25) -> dict[str, Any]:
    n = len(samples)
    if n == 0:
        return {"samples": 0, "duration_seconds": 0.0, "energy_curve_db": [], "silence_ratio": 1.0}
    step = max(1, int(RATE * window))
    curve: list[float] = []
    for i in range(0, n, step):
        seg = samples[i:i + step]
        curve.append(_db(math.sqrt(sum(s * s for s in seg) / len(seg)) / 32768.0))
    peak = max(max(samples), -min(samples))
    clipped = sum(1 for s in samples if s >= 32600 or s <= -32600)
    active = [c for c in curve if c > -50.0]
    # onset envelope on a finer grid -> tempo estimate by autocorrelation
    hop = int(RATE * 0.05)
    env = [math.sqrt(sum(s * s for s in samples[i:i + hop]) / max(1, len(samples[i:i + hop]))) for i in range(0, n, hop)]
    flux = [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
    bpm = conf = None
    onsets: list[float] = []
    if len(flux) > 40:
        m = sum(flux) / len(flux)
        sd = math.sqrt(sum((x - m) ** 2 for x in flux) / len(flux)) or 1e-9
        thr = max(m + 1.0 * sd, 0.15 * (sum(env) / len(env)))  # a steady tone has no onsets, only numerical jitter
        onsets = [round((i + 1) * 0.05, 2) for i in range(1, len(flux) - 1) if flux[i] > thr and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]]
        fm = [x - m for x in flux]
        best, best_lag, base = -1e18, None, sum(x * x for x in fm) or 1e-9
        for lag in range(int(60 / 180 / 0.05) or 1, int(60 / 60 / 0.05) + 1):  # 180..60 BPM
            if lag >= len(fm):
                break
            ac = sum(fm[i] * fm[i + lag] for i in range(len(fm) - lag)) / base
            if ac > best:
                best, best_lag = ac, lag
        if best_lag and best > 0.05 and len(onsets) >= 4:
            bpm, conf = round(60.0 / (best_lag * 0.05), 1), round(min(1.0, best), 3)
    return {"samples": n, "duration_seconds": round(n / RATE, 3), "window_seconds": window,
            "energy_curve_db": [round(c, 1) for c in curve], "approx_rms_db": round(sum(active) / len(active), 1) if active else -120.0,
            "peak_db": round(_db(peak / 32768.0), 2), "clipped_sample_ratio": round(clipped / n, 6),
            "silence_ratio": round(1 - len(active) / len(curve), 3), "onsets": onsets[:400], "bpm": bpm, "bpm_confidence": conf}


def analyze_audio(path: str | Path, ffmpeg: str, has_audio: bool | None = None, with_loudness: bool = True,
                  start: float = 0.0, duration: float | None = None) -> dict[str, Any]:
    '''Full audio profile of a file or time range; has_audio=False short-circuits (silent videos are normal).'''
    if has_audio is False:
        return {"has_audio": False}
    samples = decode_mono(path, ffmpeg, start, duration)
    if len(samples) == 0:
        return {"has_audio": False, "note": "no decodable audio samples"}
    prof = analyze_samples(samples)
    prof["has_audio"] = True
    if with_loudness and start == 0.0 and duration is None:
        prof.update(loudness(path, ffmpeg))
    return prof


def range_rms_db(curve_db: list[float], window: float, start: float, end: float) -> float | None:
    seg = curve_db[int(start / window):int(math.ceil(end / window))]
    seg = [c for c in seg if c > -90]
    return round(sum(seg) / len(seg), 1) if seg else None
