from __future__ import annotations
'''Frame-level signals from a video, computed on tiny grayscale frames (CPU-light, no numpy).

From the signals we derive shot boundaries (hard cuts, dissolves, fades), motion energy, black frames,
frozen segments and letterboxing, plus per-image quality metrics for keyframes.
'''
import json, math, statistics, subprocess
from pathlib import Path
from typing import Any
from PIL import Image, ImageFilter, ImageStat

FRAME_W = FRAME_H = 48


class AnalysisError(RuntimeError):
    '''Raised when media cannot be analysed; the message says what failed and what to try.'''


def probe(path: str | Path, ffprobe: str | None) -> dict[str, Any]:
    '''Container/stream facts. Never assumes a duration or an audio track exists.'''
    p = Path(path)
    if not p.is_file():
        raise AnalysisError(f"File not found: {p}")
    if not ffprobe:
        raise AnalysisError("ffprobe is required to analyse media (install FFmpeg or set FFPROBE_PATH).")
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnalysisError(f"ffprobe could not run: {exc}") from None
    if out.returncode != 0:
        raise AnalysisError(f"ffprobe rejected {p.name}: {(out.stderr or '').strip()[:300]}")
    data = json.loads(out.stdout or "{}")
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}

    def f(x: Any) -> float | None:
        try:
            return float(x)
        except (TypeError, ValueError):
            return None

    dur = f(fmt.get("duration")) or (f(v.get("duration")) if v else None)
    fps = None
    if v and v.get("avg_frame_rate") and "/" in str(v["avg_frame_rate"]):
        n, d = str(v["avg_frame_rate"]).split("/", 1)
        fps = round(float(n) / float(d), 3) if f(d) else None
    w = int(v["width"]) if v and v.get("width") else None
    h = int(v["height"]) if v and v.get("height") else None
    rot = 0
    for sd in (v or {}).get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"]) % 360
    rot = int((v or {}).get("tags", {}).get("rotate", rot)) % 360 if v else rot
    if rot in (90, 270) and w and h:
        w, h = h, w
    return {"path": str(p), "duration_seconds": dur, "duration_known": dur is not None and dur > 0,
            "has_video": v is not None, "has_audio": a is not None, "width": w, "height": h, "fps": fps,
            "video_codec": v.get("codec_name") if v else None, "audio_codec": a.get("codec_name") if a else None,
            "rotation": rot, "aspect_ratio": aspect_label(w, h), "size_bytes": p.stat().st_size}


def aspect_label(w: int | None, h: int | None) -> str | None:
    if not w or not h:
        return None
    r = w / h
    for label, val in (("9:16", 9 / 16), ("16:9", 16 / 9), ("1:1", 1.0), ("4:5", 4 / 5), ("3:4", 3 / 4), ("4:3", 4 / 3), ("21:9", 21 / 9)):
        if abs(r - val) / val < 0.03:
            return label
    return f"{w}:{h}"


def measure_duration_by_decode(path: str | Path, ffmpeg: str, timeout: float = 600.0) -> float | None:
    '''Fallback when the container has no duration: decode to null and read the last timestamp.'''
    try:
        out = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-progress", "pipe:1", "-"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    best = None
    for line in out.stdout.splitlines():
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                best = int(line.split("=", 1)[1]) / 1_000_000.0
            except ValueError:
                pass
    return best if best and best > 0 else None


def sample_gray_frames(path: str | Path, ffmpeg: str, fps: float = 10.0, start: float = 0.0,
                       duration: float | None = None, timeout: float = 900.0) -> list[bytes]:
    '''Decode the video to FRAME_W x FRAME_H grayscale frames at `fps` (piped; nothing is written to disk).'''
    cmd = [ffmpeg, "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-an", "-vf", f"fps={fps},scale={FRAME_W}:{FRAME_H}:flags=area,format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnalysisError(f"ffmpeg frame sampling failed: {exc}") from None
    if out.returncode != 0 and not out.stdout:
        raise AnalysisError(f"ffmpeg could not decode video frames: {out.stderr.decode('utf-8', 'replace')[:300]}")
    n = FRAME_W * FRAME_H
    data = out.stdout
    return [data[i:i + n] for i in range(0, len(data) - n + 1, n)]


def _mad_diff(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / (len(a) * 255.0)


def _luma(f: bytes) -> float:
    return sum(f) / len(f)


def analyze_frames(frames: list[bytes], fps: float, start: float = 0.0) -> dict[str, Any]:
    '''Shots, transitions, motion, black/freeze segments from sampled frames.'''
    n = len(frames)
    if n < 2:
        return {"frame_count": n, "fps": fps, "shots": [], "boundaries": [], "motion_curve": [], "black_segments": [],
                "freeze_segments": [], "letterboxed": False, "mean_luma": _luma(frames[0]) if n else None, "mean_motion": 0.0,
                "duration_analysed": n / fps}
    luma = [_luma(f) for f in frames]
    diff = [0.0] + [_mad_diff(frames[i - 1], frames[i]) for i in range(1, n)]
    med = statistics.median(diff[1:])
    mad = statistics.median([abs(d - med) for d in diff[1:]]) or 0.002
    cut_thr = max(0.07, med + 6 * max(mad, 0.003))
    t = lambda i: round(start + i / fps, 3)  # noqa: E731

    boundaries: list[dict[str, Any]] = []
    i = 1
    last_b = -10
    while i < n:
        d = diff[i]
        nb = max(diff[i - 1] if i > 1 else 0, diff[i + 1] if i + 1 < n else 0)
        # a hard cut is an isolated spike; a dissolve is a run of similar steps (handled below)
        if d >= cut_thr and (d >= 1.8 * nb or d >= 0.3) and d >= nb and i - last_b >= 2:
            boundaries.append({"time": t(i), "frame": i, "type": "cut", "strength": round(d, 4)})
            last_b = i
        i += 1
    # fades through black: luma dips near black then recovers (no single big spike required)
    dark = [l < 14 for l in luma]
    j = 0
    while j < n:
        if dark[j]:
            k = j
            while k + 1 < n and dark[k + 1]:
                k += 1
            if 0 < j and k < n - 1 and (k - j + 1) / fps <= 1.5 and not any(abs(b["frame"] - j) <= 2 or abs(b["frame"] - k) <= 2 for b in boundaries):
                boundaries.append({"time": t((j + k) // 2), "frame": (j + k) // 2, "type": "fade_black", "strength": round(max(luma[max(0, j - 3)], luma[min(n - 1, k + 3)]) / 255, 4)})
            j = k + 1
        else:
            j += 1
    # dissolves: the picture changes a lot across a short window with no single cut-sized step
    w = max(3, int(round(0.4 * fps)))
    i = w
    while i < n - w:
        d_end = _mad_diff(frames[i - w // 2], frames[i + w - w // 2]) if i + w - w // 2 < n else 0
        steps = diff[i - w // 2 + 1:i + w - w // 2 + 1]
        if d_end >= 0.10 and steps and max(steps) < 2.2 * (sum(steps) / len(steps)) and sum(steps) / len(steps) > 1.8 * med \
                and not any(abs(b["frame"] - i) <= w for b in boundaries):
            boundaries.append({"time": t(i), "frame": i, "type": "dissolve", "strength": round(d_end, 4)})
            i += w
        else:
            i += 1
    boundaries.sort(key=lambda b: b["time"])
    merged: list[dict[str, Any]] = []
    for b in boundaries:  # one dissolve is seen by overlapping windows: merge them into one boundary
        if merged and b["type"] == "dissolve" and merged[-1]["type"] == "dissolve" and b["time"] - merged[-1]["time"] < 0.7:
            m = merged[-1]
            m["frame"] = (m["frame"] + b["frame"]) // 2
            m["time"] = round((m["time"] + b["time"]) / 2, 3)
            m["strength"] = max(m["strength"], b["strength"])
        else:
            merged.append(dict(b))
    boundaries = merged

    edges = [0] + [b["frame"] for b in boundaries] + [n]
    shots = []
    for si in range(len(edges) - 1):
        a, b = edges[si], edges[si + 1]
        if b - a < 1:
            continue
        seg_d = diff[a + 1:b] if b - a > 1 else [0.0]
        shots.append({"index": len(shots), "start": t(a), "end": t(b), "duration": round((b - a) / fps, 3),
                      "mean_motion": round(sum(seg_d) / max(1, len(seg_d)), 5), "mean_luma": round(sum(luma[a:b]) / (b - a), 2),
                      "start_frame": a, "end_frame": b})

    def runs(mask: list[bool], min_len: int) -> list[tuple[int, int]]:
        out, s = [], None
        for idx, m in enumerate(mask + [False]):
            if m and s is None:
                s = idx
            elif not m and s is not None:
                if idx - s >= min_len:
                    out.append((s, idx))
                s = None
        return out

    black = [{"start": t(a), "end": t(b), "duration": round((b - a) / fps, 3)} for a, b in runs([l < 14 for l in luma], max(1, int(0.15 * fps)))]
    frozen_mask = [False] + [d < 0.0006 and luma[i] >= 14 for i, d in enumerate(diff) if i > 0]
    freeze = [{"start": t(a), "end": t(b), "duration": round((b - a) / fps, 3)} for a, b in runs(frozen_mask, max(2, int(0.7 * fps)))]

    # letterbox/pillarbox: the outer rows/columns are black in (almost) every frame
    sample = frames[:: max(1, n // 20)]
    def band_dark(rows: list[int], cols: list[int]) -> bool:
        vals = []
        for f in sample:
            px = [f[r * FRAME_W + c] for r in rows for c in cols]
            vals.append(sum(px) / len(px))
        return max(vals) < 14
    allc, allr = list(range(FRAME_W)), list(range(FRAME_H))
    letterboxed = band_dark([0, 1, 2], allc) and band_dark([FRAME_H - 3, FRAME_H - 2, FRAME_H - 1], allc)
    pillarboxed = band_dark(allr, [0, 1, 2]) and band_dark(allr, [FRAME_W - 3, FRAME_W - 2, FRAME_W - 1])

    per_sec = max(1, int(round(fps)))
    motion_curve = [round(sum(diff[k:k + per_sec]) / len(diff[k:k + per_sec]), 5) for k in range(0, n, per_sec)]
    return {"frame_count": n, "fps": fps, "duration_analysed": round(n / fps, 3), "cut_threshold": round(cut_thr, 4),
            "shots": shots, "boundaries": boundaries, "motion_curve": motion_curve, "motion_curve_step_seconds": per_sec / fps,
            "black_segments": black, "freeze_segments": freeze, "letterboxed": letterboxed, "pillarboxed": pillarboxed,
            "mean_luma": round(sum(luma) / n, 2), "mean_motion": round(sum(diff[1:]) / (n - 1), 5)}


# ------------------------------------------------------------------- keyframes & image metrics
def extract_frame(path: str | Path, ffmpeg: str, at: float, out_path: str | Path, width: int = 360, timeout: float = 60.0) -> Path:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", f"{max(0.0, at):.3f}", "-i", str(path), "-frames:v", "1",
                            "-vf", f"scale={width}:-2", "-q:v", "4", str(out)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnalysisError(f"ffmpeg frame extraction failed: {exc}") from None
    if r.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise AnalysisError(f"Could not extract a frame at {at:.2f}s from {Path(path).name}: {(r.stderr or '').strip()[:200]}")
    return out


def _px(img: Image.Image) -> Any:
    '''Pixel sequence (Pillow >= 12.1 renamed getdata; support both).'''
    return img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()


_LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], 1, 128)


def dhash(img: Image.Image) -> int:
    g = img.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(_px(g))
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def image_metrics(img: Image.Image) -> dict[str, Any]:
    '''Exposure, sharpness, colour and a crude composition proxy for one frame.'''
    rgb = img.convert("RGB")
    g = rgb.convert("L")
    st = ImageStat.Stat(g)
    hist = g.histogram()
    total = float(sum(hist)) or 1.0
    lap = g.filter(_LAPLACIAN)
    sharp = ImageStat.Stat(lap).var[0]
    r, gg, b = rgb.split()
    rg = [x - y for x, y in zip(_px(r), _px(gg))]
    yb = [0.5 * (x + y) - z for x, y, z in zip(_px(r), _px(gg), _px(b))]
    def sd(v: list[float]) -> float:
        m = sum(v) / len(v)
        return math.sqrt(sum((x - m) ** 2 for x in v) / len(v))
    def mean(v: list[float]) -> float:
        return sum(v) / len(v)
    colorfulness = math.sqrt(sd(rg) ** 2 + sd(yb) ** 2) + 0.3 * math.sqrt(mean(rg) ** 2 + mean(yb) ** 2)
    # where the detail is: centroid of edge energy and share of it in the central region
    e = g.filter(ImageFilter.FIND_EDGES).resize((32, 32), Image.BILINEAR)
    ev = list(_px(e))
    tot = sum(ev) or 1.0
    cx = sum((i % 32) * v for i, v in enumerate(ev)) / tot / 31.0
    cy = sum((i // 32) * v for i, v in enumerate(ev)) / tot / 31.0
    centre = sum(v for i, v in enumerate(ev) if 8 <= i % 32 < 24 and 8 <= i // 32 < 24) / tot
    return {"mean_luma": round(st.mean[0], 2), "contrast": round(st.stddev[0], 2), "sharpness": round(sharp, 2),
            "dark_fraction": round(sum(hist[:12]) / total, 4), "bright_fraction": round(sum(hist[244:]) / total, 4),
            "colorfulness": round(colorfulness, 2), "edge_centroid": [round(cx, 3), round(cy, 3)],
            "centre_weight": round(centre, 3), "dhash": f"{dhash(img):016x}", "size": list(img.size)}
