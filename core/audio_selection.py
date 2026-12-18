from __future__ import annotations
'''Music and SFX selection support on top of the existing media providers (nothing is generated or duplicated).

* build queries from the brief + reference style, then search through MediaManager (official provider APIs);
* rank candidates from provider metadata, and again after the preview is downloaded and measured;
* propose SFX placement opportunities from the plan (transitions, high-energy cuts, text), skipping dialogue;
* keep licence/author/source so attribution can be written. Roles stay distinct: music, sfx, dialogue, voiceover.
'''
import re
from typing import Any
from core.analysis import text as T
from core.planner import AudioSource, EditPlan, PlanAudio

MOOD_BY_STYLE = {"fast_paced": ["energetic", "upbeat"], "very_fast_paced": ["energetic", "driving"], "slow_paced": ["calm", "ambient"],
                 "medium_paced": ["groove", "light"], "high_contrast": ["bold"], "colourful": ["bright", "fun"]}
VOCAL_WORDS = {"vocal", "vocals", "lyrics", "singer", "singing", "voice", "rap"}


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def music_queries(brief: str, reference: dict[str, Any] | None, plan: EditPlan | None = None, limit: int = 4) -> dict[str, Any]:
    tags = ((reference or {}).get("style_summary") or {}).get("tags", []) or (plan.style.get("tags", []) if plan else [])
    moods: list[str] = []
    for t in tags:
        moods += MOOD_BY_STYLE.get(t, [])
    topic = [w for w in T.tokens(brief) if len(w) > 3][:3]
    queries = []
    for m in dict.fromkeys(moods) or ["background"]:
        queries.append(" ".join([m, "instrumental"]))
        if topic:
            queries.append(" ".join([m, *topic[:1], "instrumental"]))
    target = (plan.total_duration if plan and plan.clips else None) or (plan.target.duration_seconds if plan else None)
    return {"queries": list(dict.fromkeys(queries))[:limit], "moods": list(dict.fromkeys(moods)),
            "min_duration": target, "max_duration": (target * 3) if target else None,
            "rationale": "Instrumental is preferred so music does not compete with speech; mood words come from the reference style tags."}


def attribution_text(asset: dict[str, Any]) -> str:
    return f"\"{asset.get('title')}\" by {asset.get('author') or 'unknown'} ({asset.get('provider')}), {asset.get('license') or 'licence not stated'} - {asset.get('source_url')}"


def evaluate_music(asset: dict[str, Any], analysis: dict[str, Any] | None, plan: EditPlan, reference: dict[str, Any] | None,
                   wanted_moods: list[str] | None = None) -> dict[str, Any]:
    '''Score one music candidate. `asset` = MediaAsset dict; `analysis` = analyze_audio() of the downloaded preview (or None).'''
    need = plan.total_duration or plan.target.duration_seconds or 0.0
    comps: dict[str, float] = {}
    reasons: list[str] = []
    warnings: list[str] = []
    dur = asset.get("duration_seconds") or (analysis or {}).get("duration_seconds")
    if dur and need:
        comps["duration"] = 1.0 if need <= dur <= 3 * need else (0.8 if dur > 3 * need else _clip(dur / need))
        if dur < need:
            warnings.append(f"track is {dur:.0f}s but the edit needs {need:.0f}s: it would have to be looped or extended")
        reasons.append(f"duration {dur:.0f}s vs needed {need:.0f}s")
    else:
        comps["duration"] = 0.4
        warnings.append("track duration unknown")
    tgt_bpm = None
    tg = (reference or {}).get("editing_targets", {})
    if tg.get("music_bpm"):
        tgt_bpm = tg["music_bpm"]
    elif tg.get("cuts_per_minute"):
        tgt_bpm = tg["cuts_per_minute"]
    bpm = (analysis or {}).get("bpm")
    if bpm and tgt_bpm:
        best = min(abs(bpm - tgt_bpm * m) / (tgt_bpm * m) for m in (0.5, 1.0, 2.0))
        comps["tempo"] = _clip(1.0 - best * 3)
        reasons.append(f"tempo {bpm} BPM vs reference rhythm {tgt_bpm:.0f} (half/double allowed)")
    else:
        comps["tempo"] = 0.4
        warnings.append("tempo could not be measured or no reference rhythm: tempo fit unknown")
    suggested_in = 0.0
    comps["cut_sync"] = 0.4
    onsets = (analysis or {}).get("onsets") or []
    cuts = [c.timeline_start for c in plan.clips[1:]]
    if onsets and cuts:
        best_score = -1.0
        for off in [i * 0.1 for i in range(0, 60)]:
            hit = sum(1 for c in cuts if min(abs((o - off) - c) for o in onsets) <= 0.12)
            if hit / len(cuts) > best_score:
                best_score, suggested_in = hit / len(cuts), off
        comps["cut_sync"] = _clip(best_score)
        reasons.append(f"starting the track at {suggested_in:.1f}s puts {int(best_score * len(cuts))}/{len(cuts)} cuts on detected onsets")
    tags = {t.lower() for t in asset.get("tags", [])} | set(T.tokens(asset.get("title") or ""))
    moods = [T.stem(m) for m in (wanted_moods or [])]
    comps["mood"] = _clip(sum(1 for m in moods if m in {T.stem(t) for t in tags}) / len(moods)) if moods else 0.5
    if moods and comps["mood"] == 0:
        warnings.append("no tag or title matches the wanted mood; judge by listening/metadata")
    has_voice = any(a.role in ("dialogue", "voiceover") for a in plan.audio) or any(not c.mute_source_audio for c in plan.clips)
    comps["dialogue_safety"] = 1.0
    if tags & VOCAL_WORDS:
        comps["dialogue_safety"] = 0.2 if has_voice else 0.7
        warnings.append("tags suggest vocals" + ("; they would compete with the speech in this edit" if has_voice else ""))
    if has_voice and analysis and analysis.get("approx_rms_db") is not None and analysis["approx_rms_db"] > -16:
        comps["dialogue_safety"] = min(comps["dialogue_safety"], 0.5)
        warnings.append("track is loud; it must be ducked well under the speech")
    comps["technical"] = 1.0
    if analysis:
        if (analysis.get("clipped_sample_ratio") or 0) > 0.001:
            comps["technical"] -= 0.4
            warnings.append("preview is clipped")
        if (analysis.get("approx_rms_db") or 0) < -40:
            comps["technical"] -= 0.4
            warnings.append("preview is nearly silent")
    lic = (asset.get("license") or "").lower()
    flags = []
    if "noncommercial" in lic.replace("-", "").replace(" ", "") or "by-nc" in lic or "/nc" in lic:
        flags.append("non_commercial")
        warnings.append("licence restricts commercial use")
    if "by" in lic or "attribution" in lic or "creativecommons" in lic.replace(" ", ""):
        flags.append("attribution_required")
    w = {"duration": 0.2, "tempo": 0.2, "cut_sync": 0.2, "mood": 0.15, "dialogue_safety": 0.15, "technical": 0.1}
    score = sum(w[k] * comps[k] for k in w)
    return {"score": round(score, 3), "components": {k: round(v, 3) for k, v in comps.items()}, "reasons": reasons, "warnings": warnings,
            "suggested_in_seconds": round(suggested_in, 1), "licence_flags": flags, "attribution": attribution_text(asset),
            "evaluated_with_audio_analysis": analysis is not None}


def sfx_slots(plan: EditPlan, reference: dict[str, Any] | None = None, max_slots: int | None = None) -> list[dict[str, Any]]:
    '''Where an effect could help, with the reason. Slots inside dialogue are dropped; spacing keeps it sparse.'''
    voice = [(a.timeline_start, a.timeline_end) for a in plan.audio if a.role in ("dialogue", "voiceover") and a.timeline_end is not None]
    voice += [(c.timeline_start, c.timeline_end) for c in plan.clips if not c.mute_source_audio]
    slots: list[dict[str, Any]] = []
    for c in plan.clips[1:]:
        if c.transition_in.type in ("dissolve", "fade_black", "other"):
            slots.append({"time": round(c.timeline_start - c.transition_in.duration / 2, 2), "kind": "whoosh", "query": "whoosh transition", "reason": f"{c.transition_in.type} into {c.id}"})
        else:
            slots.append({"time": round(c.timeline_start, 2), "kind": "hit", "query": "short impact hit", "reason": f"hard cut into {c.id}", "optional": True})
    for x in plan.text:
        slots.append({"time": round(x.start, 2), "kind": "pop", "query": "ui pop click", "reason": f"{x.kind} {x.id} appears", "optional": True})
    slots.sort(key=lambda s: (s["time"], s.get("optional", False)))
    out: list[dict[str, Any]] = []
    cap = max_slots if max_slots is not None else max(1, int(plan.total_duration / 2))
    for s in slots:
        if any(a <= s["time"] <= b for a, b in voice):
            continue
        if out and s["time"] - out[-1]["time"] < 1.0:
            continue
        s["max_duration"] = 1.5
        out.append(s)
        if len(out) >= cap:
            break
    return out


def music_plan_item(plan: EditPlan, asset_record: dict[str, Any], suggestion: dict[str, Any], item_id: str | None = None) -> PlanAudio:
    '''Build the PlanAudio for a chosen, downloaded track (role music, ducked if there is speech).'''
    need = plan.total_duration
    start = suggestion.get("suggested_in_seconds", 0.0)
    dur = asset_record.get("duration_seconds")
    out = min(start + need, dur) if dur else start + need
    has_voice = any(a.role in ("dialogue", "voiceover") for a in plan.audio) or any(not c.mute_source_audio for c in plan.clips)
    return PlanAudio(id=item_id or f"m{sum(1 for a in plan.audio if a.role == 'music') + 1}", role="music",
                     source=AudioSource(kind="asset", path=asset_record.get("local_path"), asset_key=asset_record.get("canonical_key")),
                     in_s=start, out_s=round(out, 3), timeline_start=0.0, volume_db=-22.0 if has_voice else -14.0,
                     fade_in=0.3, fade_out=min(1.0, need / 4), duck_under=[a.id for a in plan.audio if a.role in ("dialogue", "voiceover")],
                     reason="; ".join(suggestion.get("reasons", [])[:2]), attribution={"text": suggestion.get("attribution"), "flags": suggestion.get("licence_flags", [])})


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
