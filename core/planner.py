from __future__ import annotations
'''Machine-readable, editable edit plan.

The plan is the contract between the AI's editorial reasoning and the CapCut desktop session: which source moments, in
what order, with which in/out points, transitions, crops, audio and text. It is validated against the footage index
and the asset manifest, revised with explicit operations (each bumps the revision and keeps history), and turned into
an ordered list of CapCut steps whose outcomes must be observed and recorded. Nothing here edits media.
'''
import copy
import re
from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from core.analysis.common import analysis_dir, now_iso, read_json, write_json

SCHEMA_VERSION = 1


class _Strict(BaseModel):
    '''Plan items reject unknown fields, so a typo in an operation ("volume" for "volume_db") is an error, not silently dropped.'''
    model_config = ConfigDict(extra="forbid")

TOL = 0.02  # seconds


class Crop(_Strict):
    mode: Literal["none", "fill_crop", "fit"] = "none"
    center_x: float = 0.5
    center_y: float = 0.5
    scale: float = Field(default=1.0, gt=0)
    note: str | None = None


class Transition(_Strict):
    type: Literal["cut", "dissolve", "fade_black", "other"] = "cut"
    duration: float = 0.0
    capcut_name: str | None = None  # the transition's name as seen in CapCut's panel; unknown until observed


class PlanClip(_Strict):
    id: str
    clip_id: str | None = None
    source_path: str
    in_s: float
    out_s: float
    timeline_start: float = 0.0
    speed: float = Field(default=1.0, gt=0)
    transition_in: Transition = Field(default_factory=Transition)
    crop: Crop = Field(default_factory=Crop)
    mute_source_audio: bool = True
    reason: str = ""
    selection_ref: str | None = None
    notes: str | None = None

    @property
    def duration(self) -> float:
        return (self.out_s - self.in_s) / self.speed

    @property
    def timeline_end(self) -> float:
        return self.timeline_start + self.duration


class AudioSource(_Strict):
    kind: Literal["asset", "clip_audio", "file"] = "asset"
    path: str | None = None
    clip_id: str | None = None
    asset_key: str | None = None


class PlanAudio(_Strict):
    id: str
    role: Literal["music", "sfx", "dialogue", "voiceover"]
    source: AudioSource
    in_s: float = 0.0
    out_s: float | None = None
    timeline_start: float = 0.0
    volume_db: float = 0.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    duck_under: list[str] = Field(default_factory=list)  # ids/roles of audio this should sit below
    reason: str = ""
    attribution: dict[str, Any] | None = None
    overrides: list[dict[str, Any]] = Field(default_factory=list)   # reviewed overrides of blockers: {blockers, reason, at}

    @property
    def duration(self) -> float | None:
        return None if self.out_s is None else self.out_s - self.in_s

    @property
    def timeline_end(self) -> float | None:
        return None if self.out_s is None else self.timeline_start + (self.out_s - self.in_s)


class PlanText(_Strict):
    id: str
    kind: Literal["caption", "title", "overlay"] = "caption"
    text: str
    start: float
    end: float
    position: Literal["top", "middle", "bottom", "custom"] = "bottom"
    x: float | None = None
    y: float | None = None
    style_notes: str | None = None
    reason: str = ""


class Target(_Strict):
    duration_seconds: float | None = None
    aspect_ratio: str = "9:16"
    resolution: str = "1080x1920"
    fps: int = 30


class EditPlan(BaseModel):
    schema_version: int = SCHEMA_VERSION
    project_id: str
    revision: int = 1
    status: Literal["draft", "approved"] = "draft"
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    brief: str = ""
    target: Target = Field(default_factory=Target)
    style: dict[str, Any] = Field(default_factory=dict)
    clips: list[PlanClip] = Field(default_factory=list)
    audio: list[PlanAudio] = Field(default_factory=list)
    text: list[PlanText] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    history: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def total_duration(self) -> float:
        return round(self.clips[-1].timeline_end, 3) if self.clips else 0.0


class PlanError(ValueError):
    '''A plan operation or plan file was invalid; the message says what to change.'''


# --------------------------------------------------------------------------- persistence
def plan_path(project_dir: str | Path) -> Path:
    return analysis_dir(project_dir) / "edit_plan.json"


def save_plan(project_dir: str | Path, plan: EditPlan, change: str | None = None) -> Path:
    plan.updated_at = now_iso()
    if change:
        plan.history.append({"revision": plan.revision, "at": plan.updated_at, "change": change})
    hist = analysis_dir(project_dir) / "plan_history"
    hist.mkdir(parents=True, exist_ok=True)
    write_json(hist / f"plan_r{plan.revision:03d}.json", plan.model_dump(mode="json"))
    write_json(plan_path(project_dir), plan.model_dump(mode="json"))
    return plan_path(project_dir)


def load_plan(project_dir: str | Path) -> EditPlan:
    raw = read_json(plan_path(project_dir), None)
    if raw is None:
        raise PlanError("No edit plan yet. Build one with build_edit_plan.")
    try:
        return EditPlan.model_validate(raw)
    except ValidationError as exc:
        raise PlanError(f"edit_plan.json does not match the schema: {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}") from None


def ripple(plan: EditPlan) -> float:
    '''Lay clips back to back from t=0 (the plan has one main track; transitions overlap visually but do not shift time).'''
    t = 0.0
    for c in plan.clips:
        c.timeline_start = round(t, 3)
        t += c.duration
    return round(t, 3)


# --------------------------------------------------------------------------- building
def _ratio(label: str) -> float | None:
    m = re.fullmatch(r"(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)", label or "")
    return float(m.group(1)) / float(m.group(2)) if m and float(m.group(2)) else None


def _crop_for(src_size: list[int | None] | None, target_ratio: float | None, metrics: dict[str, Any] | None) -> Crop:
    if not src_size or not src_size[0] or not src_size[1] or not target_ratio:
        return Crop(note="source size unknown: check framing visually")
    sr = src_size[0] / src_size[1]
    if abs(sr - target_ratio) / target_ratio < 0.03:
        return Crop(mode="none")
    cx = cy = 0.5
    if metrics and metrics.get("edge_centroid"):
        cx, cy = (min(0.8, max(0.2, v)) for v in metrics["edge_centroid"])
    return Crop(mode="fill_crop", center_x=round(cx, 3), center_y=round(cy, 3),
                note=f"source {src_size[0]}x{src_size[1]} is not {round(target_ratio, 3)}; crop to fill, centred on the detail (heuristic)")


def build_plan(project_id: str, brief: str, selection: dict[str, Any], reference: dict[str, Any] | None = None,
               target_duration: float | None = None, aspect_ratio: str = "9:16", resolution: str = "1080x1920", fps: int = 30,
               beat_times: list[float] | None = None, text: list[dict[str, Any]] | None = None) -> EditPlan:
    seq = selection.get("sequence") or []
    if not seq:
        raise PlanError("The selection has no clips. Run select_clips (and annotate footage) first; refusing to build an empty plan.")
    plan = EditPlan(project_id=project_id, brief=brief, target=Target(duration_seconds=target_duration, aspect_ratio=aspect_ratio,
                                                                      resolution=resolution, fps=fps))
    tr = (reference or {}).get("editing_targets", {})
    mix = tr.get("transition_mix") or {}
    dis_share = (mix.get("dissolve", 0) or 0) + (mix.get("fade_black", 0) or 0)
    every = max(2, round(1 / dis_share)) if dis_share >= 0.12 else None
    plan.style = {"source": "reference_profile" if reference else "defaults", "tags": ((reference or {}).get("style_summary") or {}).get("tags", []),
                  "targets": tr}
    tratio = _ratio(aspect_ratio)
    for i, s in enumerate(seq):
        pc = PlanClip(id=f"c{i + 1}", clip_id=s["clip_id"], source_path=s["source_path"], in_s=s["in_point"], out_s=s["out_point"],
                      crop=_crop_for(s.get("source_size"), tratio, s.get("metrics")), reason="; ".join(s.get("reasons", [])[:3]),
                      selection_ref=s["candidate_id"])
        if i > 0 and every and (i % every == 0):
            pc.transition_in = Transition(type="dissolve", duration=0.3)
        plan.clips.append(pc)
    if beat_times:
        snap_cuts_to_beats(plan, beat_times, selection)
    ripple(plan)
    for t in text or []:
        plan.text.append(PlanText(id=f"t{len(plan.text) + 1}", **t))
    plan.notes.append("Transition names are generic until observed in CapCut (see skill); the executor must record the real name.")
    return plan


def snap_cuts_to_beats(plan: EditPlan, beats: list[float], selection: dict[str, Any] | None = None, max_shift: float = 0.2) -> int:
    '''Nudge clip lengths so each cut lands on a beat, within what the source shot still allows.'''
    avail = {c["candidate_id"]: c["available"] for c in (selection or {}).get("candidates", [])}
    moved = 0
    ripple(plan)
    for c in plan.clips[:-1]:
        end = c.timeline_end
        nb = min(beats, key=lambda b: abs(b - end))
        shift = nb - end
        if abs(shift) <= max_shift and abs(shift) > TOL:
            new_out = c.out_s + shift * c.speed
            lim = avail.get(c.selection_ref or "")
            if new_out > c.in_s + 0.3 and (lim is None or new_out <= lim[1] - 0.05):
                c.out_s = round(new_out, 3)
                moved += 1
                ripple(plan)
    return moved


# --------------------------------------------------------------------------- validation
def validate_plan(plan: EditPlan, index: dict[str, Any] | None = None, manifest: dict[str, Any] | None = None,
                  tolerance_seconds: float = 0.5) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    ids = [c.id for c in plan.clips] + [a.id for a in plan.audio] + [t.id for t in plan.text]
    for dup in {i for i in ids if ids.count(i) > 1}:
        errors.append(f"duplicate item id {dup!r}")
    if not plan.clips:
        errors.append("plan has no clips")
    clips_by_id = (index or {}).get("clips", {})
    t = 0.0
    for c in plan.clips:
        if c.out_s <= c.in_s:
            errors.append(f"{c.id}: out_s ({c.out_s}) must be after in_s ({c.in_s})")
        if c.speed <= 0:
            errors.append(f"{c.id}: speed must be positive")
        if abs(c.timeline_start - t) > TOL:
            errors.append(f"{c.id}: timeline_start {c.timeline_start} leaves a gap/overlap (expected {round(t, 3)}); run ripple via a revise operation")
        t = c.timeline_end
        if not Path(c.source_path).is_file():
            errors.append(f"{c.id}: source file not found: {c.source_path}")
        rec = clips_by_id.get(c.clip_id or "")
        if index is not None:
            if rec is None:
                warnings.append(f"{c.id}: clip_id {c.clip_id!r} is not in the footage index (unanalysed source)")
            else:
                dur = rec.get("duration_seconds")
                if dur and c.out_s > dur + TOL:
                    errors.append(f"{c.id}: out_s {c.out_s} is beyond the source duration {dur}")
                if c.in_s < -TOL:
                    errors.append(f"{c.id}: in_s is negative")
                if not rec.get("usable"):
                    errors.append(f"{c.id}: source clip is flagged unusable ({', '.join(rec.get('unusable_reasons') or [])})")
                for s in rec.get("shots", []):
                    ov = min(s["end"], c.out_s) - max(s["start"], c.in_s)
                    if ov > 0.1 and not s.get("usable"):
                        warnings.append(f"{c.id}: overlaps source shot {s['index']} flagged {s['flags']}")
                    if s.get("duplicate_of") and ov > 0.1:
                        warnings.append(f"{c.id}: overlaps source shot {s['index']} which duplicates {s['duplicate_of']}")
        if c.transition_in.type != "cut" and c.transition_in.duration <= 0:
            errors.append(f"{c.id}: a {c.transition_in.type} transition needs a duration")
    seen: dict[str, int] = {}
    for c in plan.clips:
        seen[c.clip_id or c.source_path] = seen.get(c.clip_id or c.source_path, 0) + 1
    for k, n in seen.items():
        if n > 3:
            warnings.append(f"source {k} is used {n} times: check for repetition")
    total = plan.total_duration
    tgt = plan.target.duration_seconds
    if tgt and abs(total - tgt) > tolerance_seconds:
        errors.append(f"plan length {total}s differs from the target {tgt}s by more than {tolerance_seconds}s")
    assets = {a.get("local_path"): a for a in (manifest or {}).get("assets", [])}
    by_key = {a.get("canonical_key"): a for a in (manifest or {}).get("assets", [])}
    for a in plan.audio:
        end = a.timeline_end
        if end is not None and end > total + TOL:
            errors.append(f"{a.id}: audio ends at {round(end, 3)}s, after the video ends ({total}s)")
        if a.out_s is not None and a.out_s <= a.in_s:
            errors.append(f"{a.id}: out_s must be after in_s")
        if a.timeline_start < -TOL:
            errors.append(f"{a.id}: negative timeline_start")
        src = a.source
        if a.role in ("dialogue", "voiceover"):
            if src.kind == "asset":
                errors.append(f"{a.id}: {a.role} cannot come from a stock provider asset (it must be the speaker's own audio)")
            if src.kind == "clip_audio":
                owner = [c for c in plan.clips if c.clip_id == src.clip_id and not c.mute_source_audio]
                if not owner:
                    errors.append(f"{a.id}: dialogue uses clip audio of {src.clip_id}, but no plan clip from it keeps its source audio unmuted")
        else:
            rec = assets.get(src.path) or by_key.get(src.asset_key)
            if src.kind == "asset":
                if rec is None:
                    warnings.append(f"{a.id}: asset not found in the manifest; licence/attribution cannot be confirmed")
                else:
                    if rec.get("media_type") != a.role:
                        errors.append(f"{a.id}: role {a.role!r} but the asset was downloaded as {rec.get('media_type')!r}")
                    if not a.attribution:
                        warnings.append(f"{a.id}: no attribution recorded (licence: {rec.get('license')}, author: {rec.get('author')})")
            if src.path and not Path(src.path).is_file():
                errors.append(f"{a.id}: audio file not found: {src.path}")
    voice = [a for a in plan.audio if a.role in ("dialogue", "voiceover")]
    for m in (a for a in plan.audio if a.role == "music"):
        for v in voice:
            if v.timeline_end is None or m.timeline_end is None:
                continue
            if min(v.timeline_end, m.timeline_end) - max(v.timeline_start, m.timeline_start) > 0.2 and m.volume_db > -18 and v.id not in m.duck_under:
                warnings.append(f"{m.id}: music at {m.volume_db} dB overlaps {v.role} {v.id} without ducking; lower it to about -18 dB or below, or list {v.id} in duck_under")
    for x in plan.text:
        if x.end <= x.start:
            errors.append(f"{x.id}: end must be after start")
        if x.end > total + TOL or x.start < -TOL:
            errors.append(f"{x.id}: text {x.start}-{x.end}s falls outside the video (0-{total}s)")
        if x.position == "custom" and (x.x is None or x.y is None):
            errors.append(f"{x.id}: custom position needs x and y (0-1)")
        if not x.text.strip():
            errors.append(f"{x.id}: empty text")
    return {"valid": not errors, "errors": errors, "warnings": warnings, "total_duration": total, "revision": plan.revision}


# --------------------------------------------------------------------------- revision
def _find(items: list[Any], iid: str, what: str) -> Any:
    for x in items:
        if x.id == iid:
            return x
    raise PlanError(f"no {what} with id {iid!r}")


def _modified(item: Any, changes: Any, what: str) -> Any:
    '''A NEW validated instance of item's model with `changes` applied. Pydantic runs on the merged data, so coerced values
    (a string "-6" for volume_db becomes the float -6.0, a nested dict becomes its model) are what gets stored; the
    original item is untouched, so a failure here cannot leave a half-edited plan behind.'''
    if not isinstance(changes, dict) or not changes:
        raise PlanError(f"changes for {what} must be a non-empty object")
    fields = type(item).model_fields
    for k in changes:
        if k == "id" or k not in fields:
            raise PlanError(f"cannot change {k!r} on {what} (changeable: {sorted(f for f in fields if f != 'id')})")
    return type(item).model_validate({**item.model_dump(), **changes})


def _swap(items: list[Any], old: Any, new_item: Any) -> None:
    items[items.index(old)] = new_item


def _int(v: Any, what: str) -> int:
    if isinstance(v, bool) or (isinstance(v, float) and not v.is_integer()):
        raise PlanError(f"{what} must be an integer, got {v!r}")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise PlanError(f"{what} must be an integer, got {v!r}") from None


def revise_plan(plan: EditPlan, operations: list[dict[str, Any]], note: str | None = None) -> EditPlan:
    '''Apply operations atomically (all or none) to a COPY; the passed plan is never modified. Every edited item is replaced
    by a freshly validated model instance. Ops: set_trim, set_speed, set_mute, set_transition, set_crop, move_clip,
    remove_clip, insert_clip, replace_clip, add_audio, set_audio, remove_audio, add_text, set_text, remove_text, set_target.'''
    if not isinstance(operations, list) or not operations:
        raise PlanError("operations must be a non-empty list")
    new = copy.deepcopy(plan)
    for op in operations:
        kind = op.get("op") if isinstance(op, dict) else None
        try:
            if kind == "set_trim":
                c = _find(new.clips, op["id"], "clip")
                _swap(new.clips, c, _modified(c, {k: op[k] for k in ("in_s", "out_s") if k in op}, "clip"))
            elif kind == "set_speed":
                c = _find(new.clips, op["id"], "clip")
                _swap(new.clips, c, _modified(c, {"speed": op["speed"]}, "clip"))
            elif kind == "set_mute":
                c = _find(new.clips, op["id"], "clip")
                _swap(new.clips, c, _modified(c, {"mute_source_audio": op["mute"]}, "clip"))
            elif kind == "set_transition":
                c = _find(new.clips, op["id"], "clip")
                _swap(new.clips, c, _modified(c, {"transition_in": op["transition"]}, "clip"))
            elif kind == "set_crop":
                c = _find(new.clips, op["id"], "clip")
                _swap(new.clips, c, _modified(c, {"crop": op["crop"]}, "clip"))
            elif kind == "move_clip":
                c = _find(new.clips, op["id"], "clip")
                pos = _int(op["position"], "position")
                new.clips.remove(c)
                new.clips.insert(max(0, min(len(new.clips), pos)), c)
            elif kind == "remove_clip":
                new.clips.remove(_find(new.clips, op["id"], "clip"))
            elif kind in ("insert_clip", "replace_clip"):
                data = {k: v for k, v in op.items() if k not in ("op", "position", "id_to_replace")}
                nc = PlanClip.model_validate(data)
                if kind == "replace_clip":
                    _swap(new.clips, _find(new.clips, op["id_to_replace"], "clip"), nc)
                else:
                    new.clips.insert(_int(op.get("position", len(new.clips)), "position"), nc)
            elif kind == "add_audio":
                new.audio.append(PlanAudio.model_validate(op["audio"]))
            elif kind == "set_audio":
                a = _find(new.audio, op["id"], "audio item")
                _swap(new.audio, a, _modified(a, op["changes"], "audio item"))
            elif kind == "remove_audio":
                new.audio.remove(_find(new.audio, op["id"], "audio item"))
            elif kind == "add_text":
                new.text.append(PlanText.model_validate(op["text"]))
            elif kind == "set_text":
                x = _find(new.text, op["id"], "text item")
                _swap(new.text, x, _modified(x, op["changes"], "text item"))
            elif kind == "remove_text":
                new.text.remove(_find(new.text, op["id"], "text item"))
            elif kind == "set_target":
                new.target = Target.model_validate({**new.target.model_dump(), **op["target"]})
            else:
                raise PlanError(f"unknown operation {kind!r}")
        except PlanError as exc:
            raise PlanError(f"operation {op!r} failed: {exc}") from None
        except (KeyError, ValidationError, ValueError, TypeError, AttributeError) as exc:
            raise PlanError(f"operation {op!r} failed: {exc}") from None
    for what, items in (("clip", new.clips), ("audio", new.audio), ("text", new.text)):
        ids = [i.id for i in items]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise PlanError(f"duplicate {what} id(s) after revision: {dup}")
    ripple(new)
    new.revision = plan.revision + 1
    new.status = "draft"  # any change needs re-approval
    new.history = list(plan.history)
    new.history.append({"revision": new.revision, "at": now_iso(), "change": note or f"{len(operations)} operation(s): " + ", ".join(o.get("op", "?") for o in operations)})
    return new


def approve_plan(plan: EditPlan, validation: dict[str, Any]) -> EditPlan:
    if not validation["valid"]:
        raise PlanError("Cannot approve a plan with validation errors: " + "; ".join(validation["errors"][:5]))
    plan.status = "approved"
    plan.history.append({"revision": plan.revision, "at": now_iso(), "change": "approved"})
    return plan


# --------------------------------------------------------------------------- CapCut steps
def capcut_steps(plan: EditPlan) -> list[dict[str, Any]]:
    '''Ordered, observable steps for the desktop session. Each states what must be SEEN before it counts as done.'''
    steps: list[dict[str, Any]] = []

    def add(phase: str, ref: str | None, action: str, instruction: str, expected: str) -> None:
        steps.append({"step": len(steps) + 1, "phase": phase, "plan_ref": ref, "action": action, "instruction": instruction,
                      "expected_observation": expected, "record_as": f"{phase}:{ref or action}"})

    paths: list[str] = []
    for c in plan.clips:
        if c.source_path not in paths:
            paths.append(c.source_path)
    for a in plan.audio:
        if a.source.path and a.source.path not in paths:
            paths.append(a.source.path)
    for p in paths:
        add("import", Path(p).name, "import_media", f"Import {p} into CapCut's media bin (Ctrl+I, then the file dialog).", f"A thumbnail for {Path(p).name} appears in the media bin.")
    for c in plan.clips:
        add("timeline", c.id, "place_clip", f"Place {Path(c.source_path).name} on the main track at {c.timeline_start:.2f}s (after the previous clip).",
            f"The clip sits on the main track starting at {c.timeline_start:.2f}s in the timeline.")
        add("timeline", c.id, "trim_clip", f"Trim to source {c.in_s:.2f}s-{c.out_s:.2f}s (timeline duration {c.duration:.2f}s"
            + (f", speed {c.speed}x" if c.speed != 1 else "") + ").", f"The clip on the timeline is {c.duration:.2f}s long and the preview at its start shows the expected moment.")
        if c.crop.mode != "none":
            add("timeline", c.id, "set_crop", f"Scale/position the clip to fill {plan.target.aspect_ratio} (centre {c.crop.center_x:.2f},{c.crop.center_y:.2f}).",
                "The preview shows no black bars and the subject is not cut off.")
        if c.transition_in.type != "cut":
            add("transition", c.id, "add_transition", f"Add a {c.transition_in.type} ({c.transition_in.duration:.2f}s) before this clip; note the exact transition name used.",
                "A transition marker appears between the two clips and the preview shows the blend.")
        if not c.mute_source_audio:
            add("audio", c.id, "keep_source_audio", "Keep this clip's own audio.", "The clip's audio waveform is visible and unmuted.")
    for a in plan.audio:
        add("audio", a.id, f"add_{a.role}", f"Add {a.role} {Path(a.source.path or a.source.asset_key or a.source.clip_id or '?').name} at {a.timeline_start:.2f}s"
            + (f" (source {a.in_s:.2f}-{a.out_s:.2f}s)" if a.out_s is not None else "") + f", volume {a.volume_db:+.1f} dB"
            + (f", fade in {a.fade_in}s / out {a.fade_out}s" if a.fade_in or a.fade_out else "") + ".", "A new audio clip with a waveform appears on an audio track at the right position.")
    for x in plan.text:
        add("text", x.id, "add_text", f"Add {x.kind} \"{x.text}\" from {x.start:.2f}s to {x.end:.2f}s at the {x.position}" + (f" ({x.x},{x.y})" if x.position == "custom" else "")
            + (f"; style: {x.style_notes}" if x.style_notes else "") + ".", "The preview at that time shows the text in the intended place and fully inside the frame.")
    add("preview", None, "review_preview", "Play the whole timeline and sample frames at each cut.", "Preview matches the plan at every cut; note any black frames or gaps.")
    add("export", None, "export", f"Export {plan.target.resolution} at {plan.target.fps} fps (call begin_export_operation first).",
        "CapCut shows the export-complete state and the file exists in the chosen folder.")
    return steps


def plan_delta_steps(old: EditPlan, new: EditPlan) -> list[dict[str, Any]]:
    '''Steps for only what changed between two revisions (used after critique corrections).'''
    o = {c.id: c for c in old.clips}
    n = {c.id: c for c in new.clips}
    sub = EditPlan(project_id=new.project_id, target=new.target)
    changed = [c for c in new.clips if c.id not in o or o[c.id].model_dump(exclude={"timeline_start"}) != c.model_dump(exclude={"timeline_start"})
               or abs(o[c.id].timeline_start - c.timeline_start) > TOL]
    sub.clips = changed
    oa = {a.id: a for a in old.audio}
    sub.audio = [a for a in new.audio if a.id not in oa or oa[a.id] != a]
    ot = {t.id: t for t in old.text}
    sub.text = [t for t in new.text if t.id not in ot or ot[t.id] != t]
    steps = [s for s in capcut_steps(sub) if s["phase"] not in ("export",)]
    for rid in sorted(set(o) - set(n)):
        steps.insert(0, {"step": 0, "phase": "timeline", "plan_ref": rid, "action": "remove_clip", "instruction": f"Remove clip {rid} from the timeline and close the gap.",
                         "expected_observation": f"{rid} no longer appears on the timeline and following clips moved up.", "record_as": f"timeline:{rid}:remove"})
    steps.append({"step": 0, "phase": "export", "plan_ref": None, "action": "re_export", "instruction": "Re-export (begin_export_operation first) and run the critique again.",
                  "expected_observation": "A new export file newer than the operation.", "record_as": "export:re_export"})
    for i, s in enumerate(steps, 1):
        s["step"] = i
    return steps
