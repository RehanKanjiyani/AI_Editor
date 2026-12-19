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
from datetime import datetime, timezone
from pathlib import Path
from core.planner import AudioSource, EditPlan, PlanAudio, PlanError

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


# =================================================================== SFX evaluation and insertion
# What each kind of slot wants. Vocabulary matching uses provider title/tags: that is METADATA about the sound (what the
# uploader says it is), which is a legitimate signal for a sound's character, and it is labelled as such in the reasons.
SFX_KINDS: dict[str, dict[str, Any]] = {
    "whoosh": {"words": {"whoosh", "woosh", "swoosh", "swish", "sweep", "swipe", "transition", "riser", "air"}, "min": 0.3, "max": 1.5, "attack": False},
    "hit": {"words": {"hit", "impact", "thud", "boom", "punch", "slam", "stinger", "drum", "bass"}, "min": 0.1, "max": 1.5, "attack": True},
    "pop": {"words": {"pop", "click", "tap", "ui", "blip", "bubble", "button", "snap"}, "min": 0.05, "max": 0.7, "attack": True},
}
SFX_BASE_DB = -10.0
SFX_MIN_SPACING_S = 1.0
SFX_WEIGHTS = {"character": 0.30, "duration": 0.15, "timing": 0.15, "mix": 0.15, "repetition": 0.10, "licence": 0.10, "technical": 0.05}
SFX_RECOMMEND_AT = 0.55   # and the character must be confirmed by the sound's own metadata/analysis (>= 0.5)


def _voice_intervals(plan: EditPlan) -> list[tuple[float, float]]:
    v = [(a.timeline_start, a.timeline_end) for a in plan.audio if a.role in ("dialogue", "voiceover") and a.timeline_end is not None]
    return v + [(c.timeline_start, c.timeline_end) for c in plan.clips if not c.mute_source_audio]


def _music_intervals(plan: EditPlan, total: float) -> list[tuple[float, float]]:
    return [(a.timeline_start, a.timeline_end if a.timeline_end is not None else total) for a in plan.audio if a.role == "music"]


def evaluate_sfx(asset: dict[str, Any], analysis: dict[str, Any] | None, slot: dict[str, Any], plan: EditPlan, *,
                 asset_key: str | None = None) -> dict[str, Any]:
    '''Score one SFX candidate for one placement slot ({"time","kind","reason", optional "max_duration"}).

    Nothing is accepted here: the result is a reviewable proposal with per-component scores, reasons, warnings, a suggested
    placement/trim/volume (what insert would use) and licence/attribution data. `recommended` is advice, never a decision.
    '''
    kind = slot.get("kind") if slot.get("kind") in SFX_KINDS else None
    spec = SFX_KINDS.get(kind or "hit")
    t = float(slot["time"])
    total = plan.total_duration or plan.target.duration_seconds or 0.0
    comps: dict[str, float] = {}
    reasons: list[str] = []
    warnings: list[str] = []
    blockers: list[str] = []
    details: list[dict[str, str]] = []     # coded blockers: position-dependent ones (speech_overlap, outside_edit) are re-derived at insertion
    if kind is None:
        warnings.append(f"slot kind {slot.get('kind')!r} is not one of {sorted(SFX_KINDS)}; character scored from the slot query only")
    # --- character: what the uploader says the sound is vs what this slot needs (metadata, not listening)
    meta_tokens = {T.stem(w) for w in T.tokens(" ".join([asset.get("title") or "", *asset.get("tags", [])]))}
    want = {T.stem(w) for w in spec["words"]} | {T.stem(w) for w in T.tokens(slot.get("query") or "")}
    hit = sorted(meta_tokens & want)
    comps["character"] = _clip(len(hit) / 2) if hit else 0.15
    if hit:
        reasons.append(f"title/tags mention {hit}, which fits a {kind or 'generic'} slot ({slot.get('reason', 'no reason given')}) [metadata]")
    else:
        warnings.append("title/tags do not describe a sound of the kind this slot needs; character is unconfirmed (judge from the preview)")
    # --- duration
    dur = (analysis or {}).get("duration_seconds") or asset.get("duration_seconds")
    max_d = float(slot.get("max_duration") or spec["max"])
    suggested_len = None
    if dur:
        if dur < spec["min"]:
            comps["duration"] = _clip(dur / spec["min"]) * 0.7
            warnings.append(f"sound is only {dur:.2f}s; a {kind or 'generic'} effect usually needs at least {spec['min']}s")
        elif dur <= max_d:
            comps["duration"] = 1.0
            reasons.append(f"duration {dur:.2f}s fits the {max_d:.1f}s slot")
        else:
            comps["duration"] = _clip(max_d / dur) * 0.9 + 0.1
            warnings.append(f"sound is {dur:.1f}s, longer than the {max_d:.1f}s slot: it will be trimmed to {max_d:.1f}s")
        suggested_len = min(dur, max_d)
    else:
        comps["duration"] = 0.4
        warnings.append("sound duration unknown")
    # --- timing: line the sound's impact up with the moment it emphasises
    attack = None
    onsets = (analysis or {}).get("onsets") or []
    if onsets:
        attack = float(onsets[0])
    lead = 0.0
    if kind == "whoosh":
        lead = (suggested_len or 0.8) * 0.6          # the sweep builds into the cut
        reasons.append("whoosh starts early so its peak lands on the cut")
    elif attack is not None:
        lead = attack
        reasons.append(f"first transient at {attack:.2f}s is placed on the moment ({t:.2f}s)")
    start_t = round(max(0.0, t - lead), 3)
    comps["timing"] = 1.0 if (attack is not None or kind == "whoosh") else 0.6
    if attack is None and kind != "whoosh":
        warnings.append("attack position unknown (not measured): placed at the slot time; check alignment in the preview")
    if attack is not None and spec["attack"] and attack > 0.25:
        comps["timing"] = 0.5
        warnings.append(f"{attack:.2f}s of lead-in before the transient: trim it (suggested in-point applied) or the effect will feel late")
    in_s = round(attack - 0.02, 3) if (attack is not None and spec["attack"] and attack > 0.25) else 0.0
    if in_s > 0:
        start_t = round(max(0.0, t - 0.02), 3)
    if t < 0 or (total and t > total):
        blockers.append(f"slot time {t:.2f}s is outside the edit (0-{total:.2f}s)")
        details.append({"code": "outside_edit", "message": blockers[-1]})
    # --- mix: speech and music overlap
    end_t = start_t + (suggested_len or 0.5)
    voice = [iv for iv in _voice_intervals(plan) if iv[0] < end_t and iv[1] > start_t]
    music = [iv for iv in _music_intervals(plan, total) if iv[0] < end_t and iv[1] > start_t]
    comps["mix"] = 1.0
    vol = SFX_BASE_DB
    if voice:
        comps["mix"] = 0.0
        blockers.append(f"the effect would overlap speech at {start_t:.2f}-{end_t:.2f}s")
        details.append({"code": "speech_overlap", "message": blockers[-1]})
    elif music:
        comps["mix"] = 0.85
        vol = SFX_BASE_DB - 2.0
        reasons.append("music is playing here; default volume lowered 2 dB so the effect sits in the mix")
    if analysis and analysis.get("approx_rms_db") is not None and analysis["approx_rms_db"] > -14:
        vol -= 3.0
        warnings.append("effect is loud; default volume lowered a further 3 dB")
    # --- repetition: same sound again, or too many effects too close together
    others = [a for a in plan.audio if a.role == "sfx"]
    comps["repetition"] = 1.0
    if asset_key and any((a.source.asset_key == asset_key) for a in others):
        n = sum(1 for a in others if a.source.asset_key == asset_key)
        comps["repetition"] = 0.35 if n == 1 else 0.1
        warnings.append(f"this exact sound is already used {n} time(s) in the plan: repeating one effect becomes noticeable")
    near = [a for a in others if abs(a.timeline_start - start_t) < SFX_MIN_SPACING_S]
    if near:
        comps["repetition"] = min(comps["repetition"], 0.4)
        warnings.append(f"another effect ({near[0].id}) is within {SFX_MIN_SPACING_S:.0f}s of this placement")
    # --- licence / attribution
    lic = (asset.get("license") or "").lower()
    flat = lic.replace("-", "").replace(" ", "")
    flags: list[str] = []
    comps["licence"] = 1.0
    if not lic:
        comps["licence"] = 0.3
        flags.append("licence_unknown")
        warnings.append("provider did not state a licence: do not use until it is confirmed")
    if "noncommercial" in flat or "by-nc" in lic or "/nc" in lic:
        comps["licence"] = 0.0
        flags.append("non_commercial")
        blockers.append("licence restricts commercial use")
        details.append({"code": "licence_non_commercial", "message": blockers[-1]})
    public_domain = "zero" in lic or "cc0" in flat or "publicdomain" in flat
    if not public_domain and ("by" in lic.split() or "attribution" in lic or "creativecommons" in flat or "ccby" in flat):
        flags.append("attribution_required")
    # --- technical
    comps["technical"] = 1.0
    if analysis:
        if (analysis.get("clipped_sample_ratio") or 0) > 0.001:
            comps["technical"] -= 0.5
            warnings.append("preview is clipped")
        if (analysis.get("approx_rms_db") or 0) < -45:
            comps["technical"] -= 0.5
            warnings.append("preview is nearly silent")
    else:
        comps["technical"] = 0.5
        warnings.append("not measured: the preview has not been downloaded and analysed")
    score = sum(SFX_WEIGHTS[k] * comps[k] for k in SFX_WEIGHTS)
    return {"score": round(score, 3), "components": {k: round(v, 3) for k, v in comps.items()}, "reasons": reasons, "warnings": warnings,
            "blockers": blockers, "blocker_details": details, "recommended": score >= SFX_RECOMMEND_AT and not blockers and comps["character"] >= 0.5,
            "slot": {k: slot.get(k) for k in ("time", "kind", "reason", "query", "max_duration")},
            "suggested": {"timeline_start": start_t, "in_s": in_s, "out_s": round(in_s + (suggested_len or max_d), 3), "volume_db": round(vol, 1),
                          "fade_in": 0.0, "fade_out": 0.05 if (suggested_len or 0) > 0.3 else 0.0},
            "licence_flags": flags, "attribution": attribution_text(asset), "evaluated_with_audio_analysis": analysis is not None}


POSITION_DEPENDENT_BLOCKERS = {"speech_overlap", "outside_edit"}


def sfx_plan_item(plan: EditPlan, asset_record: dict[str, Any], evaluation: dict[str, Any] | None = None, *, timeline_start: float | None = None,
                  in_s: float | None = None, out_s: float | None = None, volume_db: float | None = None, item_id: str | None = None,
                  allow_blocked: bool = False, override_reason: str | None = None) -> PlanAudio:
    '''Build the PlanAudio for a chosen, downloaded sound effect. Explicit arguments override the evaluation's suggestion.

    The final interval (start, trim, clamping at the end of the edit) is recomputed HERE and re-checked against everything that
    produces speech: dialogue/voiceover audio and every clip whose source audio is not muted. An evaluation that was safe for its
    proposed time therefore does not make a different custom position safe. Evaluation blockers that do not depend on position
    (e.g. a non-commercial licence) always carry over, whatever timeline_start is. Raises PlanError for a missing/unreadable or
    non-SFX asset, a time outside the edit, an invalid trim, speech overlap, and any carried-over blocker.

    allow_blocked=True is a reviewed override of those blockers and REQUIRES override_reason; both are written into the returned
    item's `overrides` so the plan keeps a record of what was overridden and why.
    '''
    path = asset_record.get("local_path")
    if not path or not Path(path).is_file():
        raise PlanError(f"the SFX asset file is missing: {path!r}. Download it again (evaluate_audio_asset with media_type=sfx).")
    if str(asset_record.get("media_type")) not in ("sfx", "MediaType.SFX"):
        raise PlanError(f"asset was downloaded as {asset_record.get('media_type')!r}, not sfx; download it as an SFX first.")
    if allow_blocked and not (override_reason and override_reason.strip()):
        raise PlanError("allow_blocked needs override_reason: say why the blocker is acceptable; it is recorded in the plan.")
    sug = (evaluation or {}).get("suggested", {})
    t = timeline_start if timeline_start is not None else sug.get("timeline_start")
    if t is None:
        raise PlanError("timeline_start is required (no evaluation suggestion available).")
    t = float(t)
    total = plan.total_duration
    if not (0.0 <= t <= total):
        raise PlanError(f"timeline_start {t} is outside the edit (0-{total:.2f}s).")
    a_in = float(in_s if in_s is not None else sug.get("in_s", 0.0))
    dur = asset_record.get("duration_seconds")
    a_out = out_s if out_s is not None else sug.get("out_s")
    if a_out is None and dur:
        a_out = min(dur, a_in + SFX_KINDS["hit"]["max"])
    if a_out is None:
        raise PlanError("out_s is required: the sound's duration is unknown.")
    a_out = float(a_out)
    if a_in < 0 or a_out <= a_in:
        raise PlanError(f"invalid trim: in_s={a_in}, out_s={a_out}")
    if dur and a_out > dur + 0.05:
        raise PlanError(f"out_s {a_out:.2f}s is beyond the end of the sound ({dur:.2f}s).")
    if t + (a_out - a_in) > total + 0.05:
        a_out = round(a_in + (total - t), 3)
        if a_out <= a_in:
            raise PlanError("the effect would start at the very end of the edit and have no room to play.")
    end_t = t + (a_out - a_in)                                   # the FINAL interval that will be placed on the timeline
    problems: list[str] = []
    ev_details = (evaluation or {}).get("blocker_details")
    if ev_details is None:       # evaluation without codes: cannot tell which blockers were position-dependent, so keep them all
        problems += list((evaluation or {}).get("blockers") or [])
    else:
        problems += [d["message"] for d in ev_details if d["code"] not in POSITION_DEPENDENT_BLOCKERS]
    voice = [iv for iv in _voice_intervals(plan) if iv[0] < end_t and iv[1] > t]
    if voice:
        problems.append(f"the effect's final interval {t:.2f}-{end_t:.2f}s overlaps speech/source audio at "
                        f"{voice[0][0]:.2f}-{voice[0][1]:.2f}s: move it, or mute that clip's source audio in the plan first")
    if problems and not allow_blocked:
        raise PlanError("blocked: " + "; ".join(problems) + ". Choose another sound/time, or pass allow_blocked with override_reason after review.")
    vol = float(volume_db if volume_db is not None else sug.get("volume_db", SFX_BASE_DB))
    if volume_db is None and any(iv[0] < end_t and iv[1] > t for iv in _music_intervals(plan, total)):
        vol = min(vol, SFX_BASE_DB - 2.0)                         # music under the final position: keep the effect sitting in the mix
    n = sum(1 for a in plan.audio if a.role == "sfx") + 1
    ids = {a.id for a in plan.audio}
    while item_id is None and f"s{n}" in ids:
        n += 1
    slot = (evaluation or {}).get("slot") or {}
    overrides = [{"blockers": problems, "reason": override_reason.strip(), "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "final_interval": [round(t, 3), round(end_t, 3)]}] if (allow_blocked and problems) else []
    return PlanAudio(id=item_id or f"s{n}", role="sfx", source=AudioSource(kind="asset", path=path, asset_key=asset_record.get("canonical_key")),
                     in_s=a_in, out_s=round(a_out, 3), timeline_start=round(t, 3), volume_db=vol,
                     fade_in=float(sug.get("fade_in", 0.0)), fade_out=float(sug.get("fade_out", 0.0)),
                     reason="; ".join(filter(None, [slot.get("reason"), *(evaluation or {}).get("reasons", [])[:1]])),
                     attribution={"text": (evaluation or {}).get("attribution"), "flags": (evaluation or {}).get("licence_flags", [])},
                     overrides=overrides)


def slot_for(plan: EditPlan, slot_time: float, slot_kind: str | None = None, reference: dict[str, Any] | None = None) -> dict[str, Any]:
    '''The proposed slot nearest to slot_time (within 0.5 s), else a custom slot of the given kind at exactly that time.'''
    if slot_time < 0 or (plan.total_duration and slot_time > plan.total_duration):
        raise PlanError(f"slot_time {slot_time} is outside the edit (0-{plan.total_duration:.2f}s).")
    near = [s for s in sfx_slots(plan, reference, max_slots=10_000) if abs(s["time"] - slot_time) <= 0.5 and (not slot_kind or s["kind"] == slot_kind)]
    if near:
        return min(near, key=lambda s: abs(s["time"] - slot_time))
    kind = slot_kind or "hit"
    if kind not in SFX_KINDS:
        raise PlanError(f"slot_kind must be one of {sorted(SFX_KINDS)}")
    query = {"whoosh": "whoosh transition", "hit": "short impact hit", "pop": "ui pop click"}[kind]
    return {"time": round(slot_time, 2), "kind": kind, "query": query, "reason": f"custom {kind} at {slot_time:.2f}s", "max_duration": SFX_KINDS[kind]["max"]}
