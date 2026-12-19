from __future__ import annotations
'''Explainable clip selection.

Each candidate moment (a usable shot of an indexed clip) is scored on separate, inspectable components and carries
the reasons and warnings behind its score. Relevance comes from annotations and transcripts only: a file name or a
provider title containing the subject word is NOT evidence that the footage shows it. Without annotations the
selector says so (`needs_annotation`) instead of pretending to know.
'''
import statistics
from pathlib import Path
from typing import Any
from core.analysis import text as T
from core.analysis.common import analysis_dir, now_iso, write_json
from core.analysis.signals import hamming

WEIGHTS = {"relevance": 0.35, "quality": 0.20, "action": 0.10, "composition": 0.10, "reference_similarity": 0.10,
           "duration_fit": 0.05, "metadata_hint": 0.03}
TRIM_MARGIN = 0.08  # stay clear of the transition frames at shot edges


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _relevance(clip: dict[str, Any], shot: dict[str, Any], qt: list[str]) -> tuple[float | None, list[str], list[str]]:
    '''(score or None when there is no query, reasons, warnings). Evidence: annotations, transcript, weak provider tags.'''
    if not qt:
        return None, [], []
    best, reasons, warnings = 0.0, [], []
    for a in clip.get("annotations", []):
        ov = _overlap(a["start"], a["end"], shot["start"], shot["end"])
        if ov <= 0:
            continue
        cov, terms = T.coverage(qt, " ".join([a["description"], *a["tags"], *a["subjects"], *a["actions"]]))
        frac = ov / max(0.01, shot["end"] - shot["start"])
        sc = cov * _clip(0.5 + frac)
        if sc > best:
            best = sc
            reasons = [f"annotation {a['id']} ({a['start']:.1f}-{a['end']:.1f}s) matches {terms}: \"{a['description'][:80]}\""]
    for seg in (clip.get("transcript") or {}).get("segments", []):
        if _overlap(seg["start"], seg["end"], shot["start"], shot["end"]) > 0:
            cov, terms = T.coverage(qt, seg["text"])
            if cov * 0.8 > best:
                best, reasons = cov * 0.8, [f"spoken words match {terms}: \"{seg['text'][:80]}\""]
    if best == 0.0:
        overlapping = [a for a in clip.get("annotations", []) if _overlap(a["start"], a["end"], shot["start"], shot["end"]) > 0]
        mark = (clip.get("inspected") or {}).get(str(shot["index"]))
        if overlapping:
            warnings.append("inspected: an annotation covers this shot and does not match the subject")
        elif mark:
            warnings.append(f"inspected: marked as showing nothing relevant ({mark.get('note')})")
        else:
            warnings.append("needs_annotation: no annotation or transcript covers this shot; view its thumbnail and annotate it")
    return best, reasons, warnings


def _metadata_hint(clip: dict[str, Any], qt: list[str]) -> tuple[float, list[str]]:
    '''Weak ranking hint from provider/listing metadata and the filename. It is NEVER evidence that a shot shows the
    subject, so it cannot make a shot eligible; it only nudges the order among shots that already have evidence.'''
    if not qt:
        return 0.0, []
    meta = clip.get("manifest") or {}
    parts = [str(meta.get(k) or "") for k in ("title", "description", "tags", "query")]
    parts.append(Path(str(clip.get("path") or "")).stem.replace("_", " ").replace("-", " "))
    cov, terms = T.coverage(qt, " ".join(parts))
    return (_clip(cov), [f"metadata mentions {terms}"]) if cov > 0 else (0.0, [])




def _exposure(m: dict[str, Any]) -> float:
    return _clip(1.0 - abs(m["mean_luma"] - 115) / 115.0) * (1.0 - _clip(m["dark_fraction"] + m["bright_fraction"]))


def score_shot(clip: dict[str, Any], shot: dict[str, Any], qt: list[str], ref: dict[str, Any] | None,
               desired_len: float) -> dict[str, Any]:
    m = shot.get("metrics") or {}
    comps: dict[str, float | None] = {}
    reasons: list[str] = []
    warnings: list[str] = []
    rel, rr, rw = _relevance(clip, shot, qt)
    comps["relevance"] = rel
    reasons += rr
    warnings += rw
    hint, hr = _metadata_hint(clip, qt)
    comps["metadata_hint"] = hint if qt else None
    if hint > 0:
        if (rel or 0) > 0:
            reasons += [h + " (weak, supplementary)" for h in hr]
        else:
            warnings.append(f"{hr[0]} but that is metadata, not content: not eligible for the subject until a shot annotation or transcript confirms it")
    if m:
        comps["quality"] = _clip(0.5 * _clip(m["sharpness"] / 150.0) + 0.3 * _exposure(m) + 0.2 * _clip(m["contrast"] / 60.0))
        reasons.append(f"quality {comps['quality']:.2f} (sharpness {m['sharpness']:.0f}, exposure luma {m['mean_luma']:.0f})")
    else:
        comps["quality"] = 0.3
        warnings.append("no keyframe metrics")
    ref_motion = None
    if ref:
        ms = [s["mean_motion"] for s in ref.get("shots", []) if s.get("mean_motion") is not None]
        ref_motion = statistics.median(ms) if ms else None
    if ref_motion:
        comps["action"] = _clip(1.0 - abs(shot["mean_motion"] - ref_motion) / max(ref_motion, 0.02))
        reasons.append(f"motion {shot['mean_motion']:.3f} vs reference {ref_motion:.3f}")
    else:
        comps["action"] = _clip(shot["mean_motion"] / 0.04)
    ann_framing = next((a["framing"] for a in clip.get("annotations", []) if a.get("framing") and _overlap(a["start"], a["end"], shot["start"], shot["end"]) > 0), None)
    if ann_framing:
        comps["composition"] = {"good": 0.95, "ok": 0.6, "poor": 0.15}[ann_framing]
        reasons.append(f"framing annotated '{ann_framing}'")
    elif m:
        comps["composition"] = _clip(1.0 - abs(m["centre_weight"] - 0.5) * 1.5) * 0.8
        warnings.append("composition is a heuristic (edge distribution), not a judgement of the subject's framing")
    else:
        comps["composition"] = None
    if ref and ref.get("moments") and m:
        dists = []
        for mo in ref["moments"]:
            mm = mo.get("metrics")
            if mm:
                dists.append((abs(m["mean_luma"] - mm["mean_luma"]) / 255 + abs(m["contrast"] - mm["contrast"]) / 100 +
                              abs(m["colorfulness"] - mm["colorfulness"]) / 150) / 3)
        comps["reference_similarity"] = _clip(1.0 - min(dists) * 2) if dists else None
    else:
        comps["reference_similarity"] = None
    usable_len = shot["end"] - shot["start"] - 2 * TRIM_MARGIN
    comps["duration_fit"] = _clip(usable_len / desired_len) if desired_len else 1.0
    if usable_len < desired_len:
        warnings.append(f"shot only has {max(usable_len, 0):.2f}s usable, wanted {desired_len:.2f}s")
    avail = {k: v for k, v in comps.items() if v is not None}
    wsum = sum(WEIGHTS[k] for k in avail)
    score = sum(WEIGHTS[k] * v for k, v in avail.items()) / wsum if wsum else 0.0
    return {"score": round(score, 4), "components": {k: (round(v, 3) if v is not None else None) for k, v in comps.items()},
            "reasons": reasons, "warnings": warnings}


def select_clips(index: dict[str, Any], subject: str = "", target_duration: float | None = None,
                 reference: dict[str, Any] | None = None, max_uses_per_clip: int = 2, min_seg_seconds: float = 0.6,
                 max_seg_seconds: float | None = None, avoid_clip_ids: list[str] | None = None,
                 require_relevance: bool = True) -> dict[str, Any]:
    qt = T.tokens(subject)
    targets = (reference or {}).get("editing_targets", {})
    desired = float(targets.get("average_shot_length") or 2.0)
    desired = max(min_seg_seconds, min(desired, max_seg_seconds or 6.0))
    dup_losers = {d for g in index.get("duplicates", []) for d in g["duplicates"]}
    avoid = set(avoid_clip_ids or [])
    cands: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for clip in index.get("clips", {}).values():
        if clip["clip_id"] in avoid:
            skipped.append({"clip_id": clip["clip_id"], "reason": "excluded by caller"})
            continue
        if not clip.get("usable"):
            skipped.append({"clip_id": clip["clip_id"], "reason": "unusable: " + ", ".join(clip.get("unusable_reasons") or ["unknown"])})
            continue
        for shot in clip["shots"]:
            key = f"{clip['clip_id']}:{shot['index']}"
            if not shot.get("usable"):
                skipped.append({"clip_id": key, "reason": "shot flags: " + ", ".join(shot["flags"])})
                continue
            if key in dup_losers:
                skipped.append({"clip_id": key, "reason": f"duplicate of {shot.get('duplicate_of')}"})
                continue
            usable_len = shot["end"] - shot["start"] - 2 * TRIM_MARGIN
            if usable_len < min_seg_seconds:
                skipped.append({"clip_id": key, "reason": f"only {max(usable_len, 0):.2f}s usable (< {min_seg_seconds}s)"})
                continue
            sc = score_shot(clip, shot, qt, reference, desired)
            length = min(usable_len, desired)
            in_pt = shot["start"] + TRIM_MARGIN + (usable_len - length) / 2
            cands.append({"candidate_id": key, "clip_id": clip["clip_id"], "source_path": clip["path"], "shot_index": shot["index"],
                          "in_point": round(in_pt, 3), "out_point": round(in_pt + length, 3), "available": [shot["start"], shot["end"]],
                          "has_audio": (clip.get("audio") or {}).get("has_audio"), "metrics": shot.get("metrics"),
                          "source_size": [clip["probe"].get("width"), clip["probe"].get("height")],
                          "needs_annotation": any(w.startswith("needs_annotation") for w in sc["warnings"]),
                          "eligibility": ("content_evidence" if (sc["components"].get("relevance") or 0) > 0 else
                                          ("metadata_only" if (sc["components"].get("metadata_hint") or 0) > 0 else "no_evidence")),
                          **sc})
    if qt and require_relevance:
        for c in cands:
            if (c["components"].get("relevance") or 0) <= 0.0:
                c["warnings"].append("excluded from the sequence: no evidence of relevance to the subject")
    cands.sort(key=lambda c: -c["score"])

    sequence: list[dict[str, Any]] = []
    total = 0.0
    uses: dict[str, int] = {}
    pool = [c for c in cands if not (qt and require_relevance and (c["components"].get("relevance") or 0) <= 0.0)]
    while pool and (target_duration is None or total < target_duration - 0.05):
        prev = sequence[-1] if sequence else None
        best, best_adj = None, -1.0
        for c in pool:
            if uses.get(c["clip_id"], 0) >= max_uses_per_clip:
                continue
            adj = c["score"]
            notes = []
            if prev:
                if prev["clip_id"] == c["clip_id"]:
                    adj -= 0.12
                    notes.append("same clip as previous shot")
                if prev.get("metrics") and c.get("metrics"):
                    hd = hamming(int(prev["metrics"]["dhash"], 16), int(c["metrics"]["dhash"], 16))
                    if hd <= 12:
                        adj -= 0.2
                        notes.append("looks too similar to the previous shot (jump-cut risk)")
                    dl = abs(prev["metrics"]["mean_luma"] - c["metrics"]["mean_luma"])
                    adj += 0.05 * _clip(1 - dl / 120)
            c["_adj"], c["_notes"] = adj, notes
            if adj > best_adj:
                best, best_adj = c, adj
        if best is None:
            break
        pool.remove(best)
        item = {k: v for k, v in best.items() if not k.startswith("_")}
        item["components"] = {**item["components"], "continuity": round(_clip(0.5 + (best_adj - best["score"]) * 2), 3)}
        item["reasons"] = item["reasons"] + best["_notes"]
        if target_duration is not None and total + (item["out_point"] - item["in_point"]) > target_duration:
            item["out_point"] = round(item["in_point"] + (target_duration - total), 3)
            item["reasons"].append("trimmed to fit the target duration")
        total += item["out_point"] - item["in_point"]
        uses[item["clip_id"]] = uses.get(item["clip_id"], 0) + 1
        item["order"] = len(sequence) + 1
        sequence.append(item)
    # Not enough distinct shots: lengthen the chosen segments within the shot they came from (never across a cut).
    if target_duration is not None and sequence and total < target_duration - 0.05:
        for item in sequence:
            need = target_duration - total
            if need <= 0.05:
                break
            headroom = (item["available"][1] - TRIM_MARGIN) - item["out_point"]
            if headroom > 0.05:
                grow = min(headroom, need)
                item["out_point"] = round(item["out_point"] + grow, 3)
                item["reasons"].append(f"lengthened by {grow:.2f}s inside its own shot to reach the target duration")
                total += grow
    warnings = []
    if target_duration is not None and total < target_duration - 0.25:
        warnings.append(f"Shortfall: only {total:.2f}s of {target_duration:.2f}s could be filled with usable, relevant, non-duplicate footage. "
                        "Collect more footage, annotate unannotated clips, or lower the target.")
    if qt and any(c["needs_annotation"] for c in cands):
        warnings.append(f"{sum(1 for c in cands if c['needs_annotation'])} candidate shot(s) have no annotation and were not eligible for the subject; "
                        "view their contact sheets and annotate them.")
    if qt and require_relevance and cands and not sequence:
        meta_only = sum(1 for c in cands if c["eligibility"] == "metadata_only")
        warnings.append("Nothing was selected: no shot has annotation or transcript evidence for the subject "
                        f"'{subject}'" + (f" ({meta_only} shot(s) match only by provider metadata/filename, which does not count)" if meta_only else "")
                        + ". Open the contact sheets, annotate what the shots show, then select again.")
    if not cands:
        warnings.append("No usable candidate shots. Index footage first (index_footage).")
    return {"generated_at": now_iso(), "request": {"subject": subject, "target_duration": target_duration, "desired_segment_seconds": desired,
                                                  "used_reference": bool(reference)},
            "sequence": sequence, "total_duration": round(total, 3), "candidates": cands[:60], "skipped": skipped, "warnings": warnings}


def save_selection(project_dir: str | Path, selection: dict[str, Any]) -> Path:
    p = analysis_dir(project_dir) / "selection.json"
    write_json(p, selection)
    return p
