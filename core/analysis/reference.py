from __future__ import annotations
'''Reference-video analysis -> a structured STYLE PROFILE that the selector and planner consume.

Nothing here is a prose summary that cannot influence the edit: `editing_targets` carries the numbers
(shot-length distribution, cut rate, transition mix, beat sync, energy shape) the planner uses directly.
'''
import statistics
from pathlib import Path
from typing import Any
from PIL import Image
from core.analysis import audio as A, ocr, signals as S
from core.analysis.common import fingerprint, now_iso

SCHEMA_VERSION = 1


def _quantiles(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {}
    s = sorted(vals)
    q = lambda p: s[min(len(s) - 1, int(p * (len(s) - 1) + 0.5))]  # noqa: E731
    return {"min": round(s[0], 2), "p25": round(q(0.25), 2), "median": round(q(0.5), 2), "p75": round(q(0.75), 2), "max": round(s[-1], 2)}


def _pacing_label(asl: float) -> str:
    return "very_fast" if asl < 0.9 else "fast" if asl < 1.8 else "medium" if asl < 3.5 else "slow"


def analyze_reference(path: str | Path, ffmpeg: str, ffprobe: str, frames_dir: str | Path | None = None,
                      max_seconds: float = 180.0, fps: float = 12.0, ocr_samples: int = 8,
                      with_audio: bool = True) -> dict[str, Any]:
    info = S.probe(path, ffprobe)
    if not info["has_video"]:
        raise S.AnalysisError(f"{Path(path).name} has no video stream; a reference video is required.")
    duration = info["duration_seconds"] or S.measure_duration_by_decode(path, ffmpeg)
    limit = min(max_seconds, duration) if duration else max_seconds
    frames = S.sample_gray_frames(path, ffmpeg, fps=fps, duration=limit)
    sig = S.analyze_frames(frames, fps)
    shots = sig["shots"]
    limitations: list[str] = []
    if duration and duration > max_seconds:
        limitations.append(f"Only the first {max_seconds:.0f}s of {duration:.0f}s were analysed.")

    # ----- keyframe metrics per shot (composition, exposure, colour)
    fdir = Path(frames_dir) if frames_dir else None
    metrics: list[dict[str, Any]] = []
    for sh in shots[:60]:
        mid = (sh["start"] + sh["end"]) / 2
        tmp = fdir / f"shot_{sh['index']:03d}.jpg" if fdir else Path(path).parent / f".ref_{sh['index']:03d}.jpg"
        try:
            S.extract_frame(path, ffmpeg, mid, tmp, width=240)
            with Image.open(tmp) as im:
                m = S.image_metrics(im)
            m["shot"] = sh["index"]
            m["time"] = round(mid, 2)
            if fdir:
                m["frame"] = str(tmp)
            metrics.append(m)
        except S.AnalysisError as exc:
            limitations.append(f"keyframe for shot {sh['index']} unavailable: {exc}")
        finally:
            if fdir is None:
                Path(tmp).unlink(missing_ok=True)

    # ----- pacing
    lengths = [s["duration"] for s in shots]
    analysed = sig["duration_analysed"] or 1.0
    cuts = [b for b in sig["boundaries"]]
    asl = statistics.mean(lengths) if lengths else analysed
    window = 5.0
    curve = []
    t0 = 0.0
    while t0 < analysed:
        n = sum(1 for b in cuts if t0 <= b["time"] < t0 + window)
        span = min(window, analysed - t0)
        curve.append({"start": round(t0, 2), "end": round(t0 + span, 2), "cuts_per_minute": round(n / span * 60, 1)})
        t0 += window
    half = analysed / 2
    first = [s["duration"] for s in shots if s["start"] < half]
    second = [s["duration"] for s in shots if s["start"] >= half]
    trend = "steady"
    if first and second:
        r = statistics.mean(second) / statistics.mean(first)
        trend = "accelerating" if r < 0.75 else "decelerating" if r > 1.33 else "steady"
    pacing = {"shot_count": len(shots), "average_shot_length": round(asl, 3), "shot_length": _quantiles(lengths),
              "cuts_per_minute": round(len(cuts) / analysed * 60, 1), "curve": curve, "trend": trend,
              "shot_length_cv": round(statistics.pstdev(lengths) / asl, 3) if len(lengths) > 1 and asl else 0.0,
              "label": _pacing_label(asl)}

    # ----- transitions
    counts = {"cut": 0, "dissolve": 0, "fade_black": 0}
    for b in cuts:
        counts[b["type"]] = counts.get(b["type"], 0) + 1
    total_b = max(1, sum(counts.values()))
    transitions = {"counts": counts, "hard_cut_share": round(counts["cut"] / total_b, 3),
                   "items": [{"time": b["time"], "type": b["type"], "strength": b["strength"]} for b in cuts]}

    # ----- audio
    audio_prof: dict[str, Any] = {"has_audio": False}
    if with_audio and info["has_audio"]:
        try:
            audio_prof = A.analyze_audio(path, ffmpeg, True, duration=limit)
        except S.AnalysisError as exc:
            audio_prof = {"has_audio": True, "error": str(exc)}
            limitations.append(f"audio analysis failed: {exc}")
    elif with_audio:
        audio_prof = {"has_audio": False}
    onsets = audio_prof.get("onsets") or []
    if cuts and onsets:
        near = sum(1 for b in cuts if min(abs(b["time"] - o) for o in onsets) <= 0.15)
        beat_sync = round(near / len(cuts), 3)
    else:
        beat_sync = None
    audio_prof["cut_onset_alignment"] = beat_sync
    audio_prof["music_like_heuristic"] = bool(audio_prof.get("bpm_confidence") and audio_prof["bpm_confidence"] > 0.25
                                              and audio_prof.get("silence_ratio", 1) < 0.2)
    audio_prof["note"] = ("music_like_heuristic is a rhythm-regularity guess, not a classifier; speech vs music needs a transcript "
                          "or listening.")

    # ----- energy and important moments
    mc, step = sig["motion_curve"], sig["motion_curve_step_seconds"] or 1.0
    mmax = max(mc) or 1.0
    acurve = audio_prof.get("energy_curve_db") or []
    awin = audio_prof.get("window_seconds") or 0.25
    combined = []
    for i, m in enumerate(mc):
        a_seg = acurve[int(i * step / awin):int((i + 1) * step / awin)]
        a_norm = (sum(a_seg) / len(a_seg) + 60) / 60 if a_seg else 0.0
        combined.append(round(0.6 * (m / mmax) + 0.4 * max(0.0, min(1.0, a_norm)), 3))
    moments: list[dict[str, Any]] = []
    if shots:
        moments.append({"time": shots[0]["start"], "kind": "hook", "score": 1.0, "note": "first shot"})
    for i in range(1, len(combined) - 1):
        if combined[i] >= combined[i - 1] and combined[i] >= combined[i + 1] and combined[i] > 0.6:
            moments.append({"time": round(i * step, 2), "kind": "energy_peak", "score": combined[i]})
    if cuts:
        top = max(cuts, key=lambda b: b["strength"])
        moments.append({"time": top["time"], "kind": "biggest_change", "score": top["strength"]})
    if shots:
        moments.append({"time": shots[-1]["start"], "kind": "payoff", "score": 0.8, "note": "last shot"})
    for m in moments:
        near = min(metrics, key=lambda k: abs(k["time"] - m["time"]), default=None)
        if near:
            m["metrics"] = {k: near[k] for k in ("mean_luma", "contrast", "colorfulness", "sharpness", "centre_weight") if k in near}
            m["shot"] = near["shot"]
    moments = sorted(moments, key=lambda m: m["time"])

    # ----- on-screen text
    text_block: dict[str, Any] = {"available": ocr.available(), "items": [], "frames_checked": 0, "frames_with_text": 0}
    if not text_block["available"]:
        text_block["reason"] = "OCR extra not installed: text/captions in the reference were NOT analysed."
    elif ocr_samples and analysed:
        times = [analysed * (i + 0.5) / ocr_samples for i in range(ocr_samples)]
        for t in times:
            tmp = Path(path).parent / ".ref_ocr.jpg" if fdir is None else fdir / f"ocr_{int(t * 10):05d}.jpg"
            try:
                S.extract_frame(path, ffmpeg, t, tmp, width=540)
                res = ocr.read_text(tmp)
            except S.AnalysisError:
                continue
            finally:
                if fdir is None:
                    Path(tmp).unlink(missing_ok=True)
            text_block["frames_checked"] += 1
            if res["items"]:
                text_block["frames_with_text"] += 1
                text_block["items"] += [{"time": round(t, 2), **i} for i in res["items"]]
        if text_block["frames_checked"]:
            text_block["text_frame_ratio"] = round(text_block["frames_with_text"] / text_block["frames_checked"], 3)
            pos = [i["position"] for i in text_block["items"]]
            text_block["dominant_position"] = max(set(pos), key=pos.count) if pos else None

    # ----- composition summary
    comp = {"aspect_ratio": info["aspect_ratio"], "width": info["width"], "height": info["height"], "fps": info["fps"],
            "orientation": "vertical" if (info["height"] or 0) > (info["width"] or 0) else "horizontal" if (info["width"] or 0) > (info["height"] or 0) else "square",
            "letterboxed": sig["letterboxed"], "pillarboxed": sig["pillarboxed"]}
    if metrics:
        for key in ("mean_luma", "contrast", "colorfulness", "centre_weight", "sharpness"):
            comp[key] = round(statistics.mean(m[key] for m in metrics), 2)

    tags = [pacing["label"] + "_paced", f"{pacing['trend']}_pacing"]
    if transitions["hard_cut_share"] >= 0.8:
        tags.append("hard_cut_driven")
    elif counts["dissolve"] + counts["fade_black"]:
        tags.append("uses_dissolves_or_fades")
    if beat_sync is not None and beat_sync >= 0.5:
        tags.append("beat_synced_cuts")
    if comp.get("contrast", 0) > 60:
        tags.append("high_contrast")
    if comp.get("colorfulness", 0) > 60:
        tags.append("colourful")
    if text_block.get("text_frame_ratio", 0) >= 0.4:
        tags.append("text_heavy")
    description = (f"{comp['orientation']} {info['aspect_ratio']} video, {len(shots)} shots, average shot {asl:.2f}s "
                   f"({pacing['cuts_per_minute']} cuts/min, {pacing['trend']}); {int(transitions['hard_cut_share'] * 100)}% hard cuts.")
    targets = {"average_shot_length": round(asl, 3), "shot_length_quantiles": pacing["shot_length"],
               "cuts_per_minute": pacing["cuts_per_minute"], "pacing_trend": trend,
               "transition_mix": {k: round(v / total_b, 3) for k, v in counts.items()},
               "music_bpm": audio_prof.get("bpm"), "cut_onset_alignment": beat_sync,
               "has_on_screen_text": bool(text_block.get("frames_with_text")), "text_position": text_block.get("dominant_position"),
               "aspect_ratio": info["aspect_ratio"], "duration_seconds": duration}
    return {"schema_version": SCHEMA_VERSION, "analysed_at": now_iso(), "source": fingerprint(path),
            "video": {**{k: info[k] for k in ("duration_seconds", "duration_known", "width", "height", "fps", "video_codec", "audio_codec", "has_audio")},
                      "analysed_seconds": sig["duration_analysed"], "analysis_fps": fps},
            "pacing": pacing, "shots": [{k: s[k] for k in ("index", "start", "end", "duration", "mean_motion", "mean_luma")} for s in shots],
            "transitions": transitions, "energy": {"motion_curve": mc, "step_seconds": step, "combined_curve": combined},
            "moments": moments, "audio": audio_prof, "text_graphics": text_block, "composition": comp,
            "keyframe_metrics": metrics, "black_segments": sig["black_segments"], "freeze_segments": sig["freeze_segments"],
            "style_summary": {"tags": tags, "description": description}, "editing_targets": targets, "limitations": limitations}
