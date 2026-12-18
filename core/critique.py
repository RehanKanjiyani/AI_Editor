from __future__ import annotations
'''Critique of an assembled edit: compare the exported video with the plan and look for defects.

A successful export proves nothing about the edit; this module measures the file against the plan. Every check
reports pass / fail / unverified / skipped with its evidence. Things the numbers cannot establish (music vs speech
balance, whether text is attractive) are reported UNVERIFIED rather than guessed. Issues carry a specific correction:
plan operations where the fix is mechanical, and a CapCut hint always.
'''
from pathlib import Path
from typing import Any
from PIL import Image
from core.analysis import audio as A, ocr, signals as S, text as T
from core.analysis.common import analysis_dir, now_iso, sha256_file, write_json
from core.planner import EditPlan, PlanError, _ratio, revise_plan

CUT_TOL = 0.30
HASH_TOL = 26


def _issue(iid: str, severity: str, category: str, message: str, evidence: dict[str, Any] | None = None,
           ops: list[dict[str, Any]] | None = None, hint: str = "") -> dict[str, Any]:
    return {"id": iid, "severity": severity, "category": category, "message": message, "evidence": evidence or {},
            "correction": {"plan_operations": ops or [], "auto_applicable": bool(ops), "capcut_hint": hint}}


def _check(cid: str, status: str, detail: str) -> dict[str, str]:
    return {"check": cid, "status": status, "detail": detail}


def _frame(path: Path, ffmpeg: str, t: float, tmp: Path, width: int = 240) -> Image.Image | None:
    try:
        S.extract_frame(path, ffmpeg, t, tmp, width=width)
        with Image.open(tmp) as im:
            return im.convert("RGB").copy()
    except (S.AnalysisError, OSError):
        return None
    finally:
        tmp.unlink(missing_ok=True)


def _crop_to_ratio(im: Image.Image, ratio: float, cx: float, cy: float) -> Image.Image:
    w, h = im.size
    if w / h > ratio:
        nw = int(h * ratio)
        x0 = int(min(max(cx * w - nw / 2, 0), w - nw))
        return im.crop((x0, 0, x0 + nw, h))
    nh = int(w / ratio)
    y0 = int(min(max(cy * h - nh / 2, 0), h - nh))
    return im.crop((0, y0, w, y0 + nh))


def critique_export(project_dir: str | Path, plan: EditPlan, export_path: str | Path, ffmpeg: str, ffprobe: str,
                    reference: dict[str, Any] | None = None, footage_index: dict[str, Any] | None = None,
                    duration_tolerance: float | None = None) -> dict[str, Any]:
    project_dir, export = Path(project_dir), Path(export_path)
    if not export.is_file():
        raise S.AnalysisError(f"Export not found: {export}")
    info = S.probe(export, ffprobe)
    checks: list[dict[str, str]] = []
    issues: list[dict[str, Any]] = []
    tmp = analysis_dir(project_dir) / "critiques" / ".tmp_frame.jpg"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    total = plan.total_duration

    # ---- duration / resolution / aspect
    dur = info["duration_seconds"]
    tol = duration_tolerance if duration_tolerance is not None else max(0.5, 0.03 * total)
    if not dur:
        issues.append(_issue("duration_unknown", "blocking", "duration", "The export has no readable duration."))
        checks.append(_check("duration", "fail", "unreadable"))
    elif abs(dur - total) > tol:
        delta = dur - total
        ops = []
        if delta > 0 and plan.clips and plan.clips[-1].duration - delta >= 0.3:
            last = plan.clips[-1]
            ops = [{"op": "set_trim", "id": last.id, "out_s": round(last.out_s - delta * last.speed, 3)}]
        issues.append(_issue("duration_mismatch", "blocking", "duration", f"Export is {dur:.2f}s but the plan is {total:.2f}s ({delta:+.2f}s).",
                             {"export_seconds": dur, "plan_seconds": total}, ops,
                             "Compare the timeline end with the plan; trim/extend the last clip or find the missing/extra clip."))
        checks.append(_check("duration", "fail", f"{dur:.2f}s vs plan {total:.2f}s"))
    else:
        checks.append(_check("duration", "pass", f"{dur:.2f}s vs plan {total:.2f}s (tolerance {tol:.2f}s)"))
    want_res = plan.target.resolution
    got_res = f"{info['width']}x{info['height']}"
    if got_res != want_res:
        issues.append(_issue("resolution_mismatch", "blocking", "format", f"Export is {got_res}, expected {want_res}.", {"got": got_res, "want": want_res},
                             hint="Re-export with the resolution set in CapCut's export panel; check project ratio."))
        checks.append(_check("resolution", "fail", f"{got_res} vs {want_res}"))
    else:
        checks.append(_check("resolution", "pass", got_res))
    tr = _ratio(plan.target.aspect_ratio)
    if tr and info["width"] and abs(info["width"] / info["height"] - tr) / tr > 0.03:
        issues.append(_issue("aspect_mismatch", "blocking", "format", f"Aspect ratio {info['aspect_ratio']} differs from {plan.target.aspect_ratio}.",
                             hint="Change CapCut's project ratio and re-fit the clips."))
        checks.append(_check("aspect_ratio", "fail", info["aspect_ratio"] or "?"))
    else:
        checks.append(_check("aspect_ratio", "pass", info["aspect_ratio"] or "?"))
    if info["fps"] and abs(info["fps"] - plan.target.fps) > 0.6:
        issues.append(_issue("fps_mismatch", "warning", "format", f"Frame rate {info['fps']} differs from the planned {plan.target.fps}."))

    # ---- picture signals
    fps = 12.0
    sig = S.analyze_frames(S.sample_gray_frames(export, ffmpeg, fps=fps, duration=min(dur or 600, 600)), fps)
    planned_cuts = [(c.id, c.timeline_start, c.transition_in.type) for c in plan.clips[1:]]
    detected = list(sig["boundaries"])
    used: set[int] = set()
    for cid, t, ttype in planned_cuts:
        tol_c = CUT_TOL + (0.25 if ttype != "cut" else 0)
        cand = [(abs(b["time"] - t), i) for i, b in enumerate(detected) if i not in used and abs(b["time"] - t) <= tol_c + 0.35]
        if not cand:
            checks.append(_check(f"cut:{cid}", "fail", f"no cut detected near {t:.2f}s"))
            issues.append(_issue(f"cut_missing_{cid}", "warning", "cuts", f"No picture change found at the planned cut {t:.2f}s (before {cid}). The clip may be missing, or the neighbouring shots look alike.",
                                 {"planned_time": t}, hint="Scrub the timeline at this time and check the clip boundary."))
            continue
        off, i = min(cand)
        used.add(i)
        shift = detected[i]["time"] - t
        if off > tol_c:
            prev = next(c for c in plan.clips if abs(c.timeline_end - t) < 0.01)
            ops = [{"op": "set_trim", "id": prev.id, "out_s": round(prev.out_s + shift * prev.speed, 3)}] if abs(shift) < 1.0 and prev.duration + shift > 0.3 else []
            issues.append(_issue(f"cut_timing_{cid}", "warning", "cuts", f"Cut before {cid} happens at {detected[i]['time']:.2f}s, planned {t:.2f}s ({shift:+.2f}s).",
                                 {"planned": t, "detected": detected[i]["time"]}, ops, "Trim the previous clip's end by that amount and ripple."))
            checks.append(_check(f"cut:{cid}", "fail", f"{shift:+.2f}s off"))
        else:
            checks.append(_check(f"cut:{cid}", "pass", f"{shift:+.2f}s"))
    extra = [b for i, b in enumerate(detected) if i not in used]
    if extra:
        issues.append(_issue("unplanned_cuts", "warning", "cuts", f"{len(extra)} picture change(s) at {[b['time'] for b in extra][:6]}s are not in the plan (an effect, flash, or an extra clip?).",
                             {"times": [b["time"] for b in extra]}, hint="Inspect those times in CapCut for stray clips or effects."))
        checks.append(_check("unplanned_cuts", "fail", f"{len(extra)} extra"))
    else:
        checks.append(_check("unplanned_cuts", "pass", "none"))

    # ---- black frames, gaps, freezes
    fade_times = [c.timeline_start for c in plan.clips if c.transition_in.type == "fade_black"]
    bad_black = [b for b in sig["black_segments"] if not any(abs(b["start"] - ft) < 1.0 for ft in fade_times)]
    if bad_black:
        issues.append(_issue("black_frames", "blocking", "gaps", f"Black frames at {[(b['start'], b['end']) for b in bad_black][:5]}: an accidental gap or a clip that did not load.",
                             {"segments": bad_black}, hint="Look for a gap on the main track or a missing/failed clip at those times; ripple-delete the gap."))
        checks.append(_check("black_frames", "fail", f"{len(bad_black)} segment(s)"))
    else:
        checks.append(_check("black_frames", "pass", "none"))
    idx_clips = (footage_index or {}).get("clips", {})
    freezes = []
    for f in sig["freeze_segments"]:
        if f["duration"] < 1.0:
            continue
        owner = next((c for c in plan.clips if c.timeline_start - 0.1 <= f["start"] < c.timeline_end), None)
        shots_static = False
        if owner and idx_clips.get(owner.clip_id or ""):
            shots_static = any("static" in s["flags"] and min(s["end"], owner.out_s) - max(s["start"], owner.in_s) > 0.2 for s in idx_clips[owner.clip_id]["shots"])
        if not shots_static:
            freezes.append({**f, "clip": owner.id if owner else None})
    if freezes:
        issues.append(_issue("unwanted_freeze", "warning", "freeze", f"Picture is frozen for >=1s at {[(f['start'], f['end']) for f in freezes][:4]} although the source is not static.",
                             {"segments": freezes}, hint="Check for a still frame from a clip that ended early or a clip sped to 0."))
        checks.append(_check("freeze_frames", "fail", f"{len(freezes)} segment(s)"))
    else:
        checks.append(_check("freeze_frames", "pass", "none"))

    # ---- pacing
    shots = sig["shots"]
    if len(shots) >= 3:
        lens = [s["duration"] for s in shots]
        asl = sum(lens) / len(lens)
        plan_asl = sum(c.duration for c in plan.clips) / len(plan.clips)
        ref_asl = ((reference or {}).get("editing_targets") or {}).get("average_shot_length")
        if abs(asl - plan_asl) / plan_asl > 0.35:
            issues.append(_issue("pacing_vs_plan", "warning", "pacing", f"Average shot length {asl:.2f}s differs from the plan's {plan_asl:.2f}s.", {"export_asl": asl, "plan_asl": plan_asl}))
            checks.append(_check("pacing", "fail", f"{asl:.2f}s vs plan {plan_asl:.2f}s"))
        elif max(lens) > 2.5 * max(asl, 0.5) and max(lens) > 2.0:
            issues.append(_issue("pacing_outlier", "warning", "pacing", f"One shot lasts {max(lens):.2f}s, {max(lens) / asl:.1f}x the average: pacing is uneven."))
            checks.append(_check("pacing", "fail", "uneven"))
        else:
            checks.append(_check("pacing", "pass", f"average shot {asl:.2f}s" + (f" (reference {ref_asl:.2f}s)" if ref_asl else "")))
    else:
        checks.append(_check("pacing", "skipped", "fewer than 3 shots detected"))

    # ---- content fidelity: does each planned moment actually appear where planned?
    ok_n = bad_n = 0
    for c in plan.clips:
        mid_t = c.timeline_start + c.duration / 2
        src_t = c.in_s + (c.out_s - c.in_s) / 2
        ex = _frame(export, ffmpeg, min(mid_t, (dur or mid_t) - 0.05), tmp)
        sr = _frame(Path(c.source_path), ffmpeg, src_t, tmp)
        if ex is None or sr is None:
            checks.append(_check(f"content:{c.id}", "unverified", "frame could not be extracted"))
            continue
        if tr:
            sr = _crop_to_ratio(sr, tr, c.crop.center_x, c.crop.center_y) if c.crop.mode != "fit" else sr
        d = S.hamming(S.dhash(ex), S.dhash(sr))
        if d > HASH_TOL:
            bad_n += 1
            issues.append(_issue(f"content_mismatch_{c.id}", "blocking", "content", f"At {mid_t:.2f}s the export does not look like {Path(c.source_path).name} at {src_t:.2f}s (perceptual distance {d}/64).",
                                 {"distance": d, "threshold": HASH_TOL, "timeline_time": mid_t, "source_time": src_t},
                                 hint=f"Check that {c.id} is the right clip, trimmed to {c.in_s:.2f}-{c.out_s:.2f}s, not mirrored/zoomed heavily. Effects or filters can also raise the distance; confirm visually."))
            checks.append(_check(f"content:{c.id}", "fail", f"distance {d}"))
        else:
            ok_n += 1
            checks.append(_check(f"content:{c.id}", "pass", f"distance {d}"))

    # ---- text overlays
    for x in plan.text:
        mid = (x.start + x.end) / 2
        if ocr.available():
            fr = Path(tmp)
            try:
                S.extract_frame(export, ffmpeg, mid, fr, width=540)
                res = ocr.read_text(fr)
            except S.AnalysisError:
                res = {"items": []}
            finally:
                fr.unlink(missing_ok=True)
            cov = max((T.coverage(T.tokens(x.text), i["text"])[0] for i in res["items"]), default=0.0)
            if cov < 0.6:
                issues.append(_issue(f"text_missing_{x.id}", "blocking", "text", f"Text {x.id} \"{x.text}\" was not read from the export at {mid:.2f}s.", {"time": mid}, hint="Check the text clip's timing, layer and visibility."))
                checks.append(_check(f"text:{x.id}", "fail", "not found by OCR"))
            else:
                hit = max(res["items"], key=lambda i: T.coverage(T.tokens(x.text), i["text"])[0])
                if x.position != "custom" and hit["position"] != x.position:
                    issues.append(_issue(f"text_position_{x.id}", "warning", "text", f"Text {x.id} appears at the {hit['position']} but the plan says {x.position}.", {"bbox": hit["bbox_norm"]},
                                         None, "Move the text to the planned region."))
                    checks.append(_check(f"text:{x.id}", "fail", f"at {hit['position']}"))
                elif min(hit["bbox_norm"][:2]) < 0.02 or max(hit["bbox_norm"][2:]) > 0.98:
                    issues.append(_issue(f"text_edge_{x.id}", "warning", "text", f"Text {x.id} touches the frame edge.", {"bbox": hit["bbox_norm"]}, hint="Scale down or move inward (safe margins)."))
                    checks.append(_check(f"text:{x.id}", "fail", "touches the edge"))
                else:
                    checks.append(_check(f"text:{x.id}", "pass", f"read by OCR at the {hit['position']}"))
        else:
            checks.append(_check(f"text:{x.id}", "unverified", "OCR not installed: text content, position and edge margins need a visual check of the preview"))

    # ---- audio
    expects_audio = bool(plan.audio) or any(not c.mute_source_audio for c in plan.clips)
    if not info["has_audio"]:
        if expects_audio:
            issues.append(_issue("audio_missing", "blocking", "audio", "The plan has audio but the export has no audio stream.", hint="Unmute tracks / check the export settings include audio."))
            checks.append(_check("audio_present", "fail", "no audio stream"))
        else:
            checks.append(_check("audio_present", "pass", "silent edit, as planned"))
    else:
        ap = A.analyze_audio(export, ffmpeg, True)
        lufs, tp = ap.get("lufs"), ap.get("true_peak_dbtp")
        if (tp is not None and tp > -1.0) or (ap.get("clipped_sample_ratio") or 0) > 0.001:
            ops = [{"op": "set_audio", "id": a.id, "changes": {"volume_db": round(a.volume_db - 4.0, 1)}} for a in plan.audio]
            issues.append(_issue("audio_clipping", "blocking", "audio", f"Audio peaks at {tp} dBTP (clipped sample ratio {ap.get('clipped_sample_ratio')}): it is distorted.", {"true_peak_dbtp": tp, "clipped_ratio": ap.get("clipped_sample_ratio")},
                                 ops, "Lower the loudest tracks by about 4 dB (and the clip volume if source audio is kept)."))
            checks.append(_check("audio_clipping", "fail", f"true peak {tp} dBTP"))
        else:
            checks.append(_check("audio_clipping", "pass", f"true peak {tp} dBTP"))
        if lufs is not None:
            if lufs > -8:
                issues.append(_issue("audio_too_loud", "warning", "audio", f"Integrated loudness {lufs} LUFS is very loud.", {"lufs": lufs}, [{"op": "set_audio", "id": a.id, "changes": {"volume_db": round(a.volume_db - 3.0, 1)}} for a in plan.audio], "Lower overall volume ~3 dB."))
                checks.append(_check("loudness", "fail", f"{lufs} LUFS"))
            elif lufs < -26:
                issues.append(_issue("audio_too_quiet", "warning" if lufs > -40 else "blocking", "audio", f"Integrated loudness {lufs} LUFS is very quiet.", {"lufs": lufs}, [{"op": "set_audio", "id": a.id, "changes": {"volume_db": round(a.volume_db + 4.0, 1)}} for a in plan.audio], "Raise volume ~4 dB."))
                checks.append(_check("loudness", "fail", f"{lufs} LUFS"))
            else:
                checks.append(_check("loudness", "pass", f"{lufs} LUFS"))
        if expects_audio and ap.get("silence_ratio", 0) > 0.5:
            issues.append(_issue("audio_mostly_silent", "warning", "audio", f"{int(ap['silence_ratio'] * 100)}% of the export is silent although audio was planned.", hint="Check mute states and track positions."))
            checks.append(_check("audio_silence", "fail", f"{ap['silence_ratio']}"))
        checks.append(_check("audio_balance", "unverified", "music-vs-speech balance cannot be judged from the mixed file; listen to a speech section or check track volumes against the plan"))

    passed = not any(i["severity"] == "blocking" for i in issues)
    result = {"schema_version": 1, "created_at": now_iso(), "project_id": plan.project_id, "plan_revision": plan.revision,
              "export": {"path": str(export.resolve()), "sha256": sha256_file(export), "duration_seconds": dur, "resolution": got_res, "fps": info["fps"]},
              "passed": passed, "blocking_issue_count": sum(1 for i in issues if i["severity"] == "blocking"), "warning_count": sum(1 for i in issues if i["severity"] == "warning"),
              "checks": checks, "issues": issues, "unverified": [c["check"] for c in checks if c["status"] == "unverified"],
              "summary": (f"{'PASSED' if passed else 'FAILED'}: {sum(1 for c in checks if c['status'] == 'pass')} checks passed, {sum(1 for c in checks if c['status'] == 'fail')} failed, "
                          f"{sum(1 for c in checks if c['status'] == 'unverified')} unverified. A pass means no measurable defect was found; it does not prove the edit is good.")}
    out = analysis_dir(project_dir) / "critiques" / f"critique_{result['export']['sha256'][:8]}_r{plan.revision:03d}.json"
    write_json(out, result)
    result["saved_to"] = str(out)
    return result


def apply_corrections(plan: EditPlan, critique: dict[str, Any], issue_ids: list[str] | None = None) -> tuple[EditPlan, list[dict[str, Any]]]:
    '''Apply the mechanical plan operations from critique issues. Returns (new plan, issues still needing manual action).'''
    ops: list[dict[str, Any]] = []
    manual: list[dict[str, Any]] = []
    for i in critique["issues"]:
        if issue_ids and i["id"] not in issue_ids:
            continue
        if i["correction"]["plan_operations"]:
            ops += i["correction"]["plan_operations"]
        else:
            manual.append(i)
    if not ops:
        return plan, manual
    try:
        return revise_plan(plan, ops, note="applied critique corrections: " + ", ".join(i["id"] for i in critique["issues"] if i["correction"]["plan_operations"])), manual
    except PlanError:
        raise
