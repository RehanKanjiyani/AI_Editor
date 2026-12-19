from __future__ import annotations
'''analysis-tools MCP server: the editing intelligence.

Reference-style analysis, footage indexing, explainable clip selection, the machine-readable edit plan, music/SFX
selection and the post-export critique. It never edits media and never touches CapCut; the plan it produces is
carried out in CapCut by the desktop-control tools, and the results are verified by workflow-tools.
Local analysis uses FFmpeg + Pillow only (CPU). Semantic understanding of footage comes from annotations that any
model or person writes after looking at contact sheets (make_contact_sheet); no AI provider is required.
'''
import logging, sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import audio_selection as AS, planner as P, selection as SEL
from core.analysis import audio as A, ocr, signals as S, transcript as TR
from core.analysis.common import analysis_dir, now_iso, read_json, write_json
from core.analysis.footage import FootageIndex
from core.analysis.reference import analyze_reference
from core.config import AppConfig
from core.critique import apply_corrections, critique_export as run_critique
from core.media_manager import MediaManager
from core.models import MediaType
from core.workflow import WorkflowManager
from mcp_servers.common import guarded
from mcp_servers.stdio_fallback import create_mcp_server

logging.basicConfig(stream=sys.stderr, level=logging.INFO)
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
_WF: WorkflowManager | None = None
_MM: MediaManager | None = None

mcp = create_mcp_server("analysis-tools", "Editing intelligence: reference analysis, footage index, clip selection, edit plan, music/SFX selection, post-export critique.")


def _wf() -> WorkflowManager:
    global _WF
    if _WF is None:
        _WF = WorkflowManager(AppConfig.from_env(project_root=ROOT))
    return _WF


def _mm() -> MediaManager:
    global _MM
    if _MM is None:
        _MM = MediaManager(_wf().config)
    return _MM


def _pdir(pid: str) -> Path:
    _wf().load_project(pid)  # must exist
    return _wf().project_dir(pid)


def _need_ff() -> tuple[str, str]:
    c = _wf().config
    if not (c.ffmpeg_path and c.ffprobe_path):
        raise S.AnalysisError("ffmpeg and ffprobe are required (install FFmpeg, add it to PATH, or set FFMPEG_PATH/FFPROBE_PATH).")
    return c.ffmpeg_path, c.ffprobe_path


def _index(pid: str) -> FootageIndex:
    c = _wf().config
    return FootageIndex(_pdir(pid), c.ffmpeg_path, c.ffprobe_path)


def _reference(pdir: Path) -> dict[str, Any] | None:
    return read_json(analysis_dir(pdir) / "reference_profile.json", None)


def _resolve(pdir: Path, p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else pdir / path


@mcp.tool()
@guarded
def analysis_status() -> dict[str, Any]:
    '''What analysis can run here: ffmpeg/ffprobe, and which optional extras (local transcription, on-screen-text OCR) are installed.'''
    c = _wf().config
    try:
        import faster_whisper  # type: ignore  # noqa: F401
        whisper = True
    except ImportError:
        whisper = False
    return {"ok": True, "ffmpeg": c.ffmpeg_path, "ffprobe": c.ffprobe_path, "can_analyse_video": bool(c.ffmpeg_path and c.ffprobe_path),
            "optional": {"transcription_faster_whisper": whisper, "ocr_rapidocr": ocr.available()},
            "note": "Without the optional extras, speech must be supplied via import_transcript and on-screen text is reported as not analysed."}


# ------------------------------------------------------------------ reference
@mcp.tool()
@guarded
def analyze_reference_video(project_id: str, video_path: str, max_seconds: float = 180.0, ocr_samples: int = 8) -> dict[str, Any]:
    '''Analyse a reference video into a structured style profile saved at analysis/reference_profile.json.

    Measures shots and cut rate, pacing curve, transitions (cut/dissolve/fade), motion+audio energy, key moments, tempo and cut/beat alignment, aspect
    and composition, and (with the OCR extra) on-screen text. `editing_targets` holds the numbers later stages use. CPU-only.
    video_path may be absolute or relative to the project folder.
    '''
    pdir = _pdir(project_id)
    ff, fp = _need_ff()
    prof = analyze_reference(_resolve(pdir, video_path), ff, fp, frames_dir=analysis_dir(pdir) / "reference_frames", max_seconds=max_seconds, ocr_samples=ocr_samples)
    write_json(analysis_dir(pdir) / "reference_profile.json", prof)
    return {"ok": True, "saved_to": str(analysis_dir(pdir) / "reference_profile.json"), "style_summary": prof["style_summary"], "editing_targets": prof["editing_targets"],
            "moments": prof["moments"], "limitations": prof["limitations"], "text_graphics_available": prof["text_graphics"]["available"]}


@mcp.tool()
@guarded
def get_reference_profile(project_id: str, full: bool = False) -> dict[str, Any]:
    '''Return the saved reference profile (summary by default; full=true for every shot, curve and keyframe metric).'''
    prof = _reference(_pdir(project_id))
    if not prof:
        return {"ok": False, "error": "No reference analysed yet.", "next": "analyze_reference_video(project_id, video_path)"}
    return {"ok": True, "profile": prof if full else {k: prof[k] for k in ("source", "video", "style_summary", "editing_targets", "transitions", "audio", "composition", "limitations")}}


# ------------------------------------------------------------------ footage
@mcp.tool()
@guarded
def index_footage(project_id: str, paths: list[str] | None = None, max_seconds: float = 600.0, force: bool = False) -> dict[str, Any]:
    '''Index clips: shots, thumbnails, exposure/sharpness/motion, black/static/blurry flags, duplicate shots, audio presence. Results are saved per
    clip with its original path and hash (and provider metadata from the assets manifest). paths=None indexes every video under assets/footage.
    Unknown durations and silent videos are handled and reported, not assumed.'''
    pdir = _pdir(project_id)
    _need_ff()
    fi = _index(project_id)
    files = [_resolve(pdir, p) for p in paths] if paths else sorted(f for f in (pdir / "assets" / "footage").rglob("*") if f.suffix.lower() in VIDEO_EXTS)
    done, failed = [], []
    for f in files:
        try:
            r = fi.index_clip(f, max_seconds, force)
            done.append({"clip_id": r["clip_id"], "path": r["path"], "usable": r.get("usable"), "shots": len(r.get("shots", [])), "already_indexed": r.get("already_indexed", False),
                         "unusable_reasons": r.get("unusable_reasons"), "limitations": r.get("limitations")})
        except (S.AnalysisError, OSError) as exc:
            failed.append({"path": str(f), "error": str(exc)})
    return {"ok": not failed or bool(done), "indexed": done, "failed": failed, "next": "make_contact_sheet then annotate_footage for what each clip shows; then select_clips."}


@mcp.tool()
@guarded
def get_footage_index(project_id: str, clip_id: str | None = None) -> dict[str, Any]:
    '''Summary of all indexed clips, or the full record (shots, flags, annotations, transcript, manifest link) of one clip_id.'''
    return {"ok": True, "index": _index(project_id).summary(clip_id)}


@mcp.tool()
@guarded
def make_contact_sheet(project_id: str, clip_id: str | None = None, page: int = 1, per_page: int = 12, only_uninspected: bool = False) -> dict[str, Any]:
    '''Write ONE PAGE of a contact sheet and return its image path plus paging data. Every indexed shot is covered across pages (nothing is dropped): shots are ordered by
    clip then shot number, `per_page` tiles per page, each tile labelled with clip id, shot number, source-time range and inspection status. clip_id=None covers the whole
    project. Response: page, total_pages, next_page (null on the last page), next_call, and `tiles` (clip_id, shot_index, start, end, source_path, status). Look at the image,
    then annotate_footage (shot_index=...) for what you SEE, or mark_shots_inspected for shots that show nothing relevant. only_uninspected=true shows just usable shots still
    needing inspection; that set shrinks as you work, so keep requesting page 1. Check get_annotation_coverage to know when everything has been looked at.'''
    res = _index(project_id).contact_sheet_page(clip_id, page, per_page, only_uninspected=only_uninspected)
    return {"ok": True, "contact_sheet": res["path"], **res}


@mcp.tool()
@guarded
def annotate_footage(project_id: str, clip_id: str, start: float | None = None, end: float | None = None, description: str = "", tags: list[str] | None = None,
                     subjects: list[str] | None = None, actions: list[str] | None = None, framing: str | None = None, quality_note: str | None = None,
                     shot_index: int | None = None, annotation_id: str | None = None) -> dict[str, Any]:
    '''Record what is actually visible in a time range of a clip (description required). Give start+end (seconds in the SOURCE clip) or a shot_index (range defaults to
    that shot). The annotation is linked to the clip, its source file and the shots it overlaps. framing: good | ok | poor. An identical annotation is not added twice
    (returns the existing one with duplicate=true); pass annotation_id to correct an existing annotation in place. This is the evidence the selector uses for relevance;
    file names, titles and image metrics are NOT. Write only what you can see in the thumbnails or preview; never describe a shot you have not looked at.'''
    ann = _index(project_id).annotate(clip_id, start, end, description, tags, subjects, actions, framing, quality_note, shot_index=shot_index, annotation_id=annotation_id)
    return {"ok": True, "annotation": ann, "duplicate": bool(ann.get("duplicate")), "coverage": _index(project_id).coverage(clip_id, limit=5)["totals"]}


@mcp.tool()
@guarded
def mark_shots_inspected(project_id: str, clip_id: str, shot_indices: list[int], note: str) -> dict[str, Any]:
    '''Record that you LOOKED at these shots (contact sheet or preview) and they show nothing relevant, with a note saying what they show instead. This is different
    from uninspected shots: it makes coverage complete without inventing a description. Use annotate_footage when the shot does show something. Shots that already have
    annotations are skipped. Never mark shots you have not looked at.'''
    res = _index(project_id).mark_inspected(clip_id, shot_indices, note)
    return {"ok": True, **res, "coverage": _index(project_id).coverage(clip_id, limit=5)["totals"]}


@mcp.tool()
@guarded
def get_annotation_coverage(project_id: str, clip_id: str | None = None, limit: int = 20) -> dict[str, Any]:
    '''Which shots have been inspected: per shot annotated | partially_annotated | inspected_nothing_relevant | uninspected (unusable shots are listed but need no inspection).
    `complete` is true only when every usable shot is annotated or explicitly marked. `next_to_inspect` lists what to look at next (clip, shot, time range).'''
    return {"ok": True, **_index(project_id).coverage(clip_id, limit)}


@mcp.tool()
@guarded
def import_transcript(project_id: str, clip_id: str, srt_text: str | None = None, segments: list[dict[str, Any]] | None = None, backend: str = "imported") -> dict[str, Any]:
    '''Attach a speech transcript to a clip: SRT text or segments [{start,end,text}] from any tool/model.'''
    if bool(srt_text) == bool(segments):
        raise ValueError("Provide exactly one of srt_text or segments.")
    segs = TR.parse_srt(srt_text) if srt_text else TR.normalise_segments(segments or [])
    if not segs:
        raise ValueError("No valid transcript segments found.")
    return {"ok": True, **_index(project_id).set_transcript(clip_id, segs, backend)}


@mcp.tool()
@guarded
def transcribe_clip(project_id: str, clip_id: str, model_size: str = "tiny") -> dict[str, Any]:
    '''Transcribe a clip locally on CPU with faster-whisper if it is installed (optional). Otherwise returns available=false; use import_transcript.'''
    fi = _index(project_id)
    clip = fi.summary(clip_id)
    if not (clip.get("audio") or {}).get("has_audio"):
        return {"ok": True, "available": False, "reason": "This clip has no audio track."}
    res = TR.transcribe(clip["path"], model_size)
    if not res["available"]:
        return {"ok": False, **res}
    fi.set_transcript(clip_id, res["segments"], res["backend"])
    return {"ok": True, "available": True, "language": res.get("language"), "segments": len(res["segments"])}


@mcp.tool()
@guarded
def search_footage(project_id: str, query: str, limit: int = 10) -> dict[str, Any]:
    '''Find moments by what annotations and transcripts say (never by file name). Returns source path + timestamps for each hit.'''
    return {"ok": True, "hits": _index(project_id).search(query, limit)}


@mcp.tool()
@guarded
def select_clips(project_id: str, subject: str = "", target_duration: float | None = None, max_uses_per_clip: int = 2, avoid_clip_ids: list[str] | None = None,
                 require_relevance: bool = True, use_reference: bool = True) -> dict[str, Any]:
    '''Choose moments for the edit. Each candidate shows score components (relevance, quality, action, composition, reference similarity, duration fit,
    continuity), reasons, warnings, source path and in/out points. Duplicates, unusable and flagged shots are excluded with reasons. Unannotated footage cannot
    satisfy a subject: warnings say which shots need annotation. Saved to analysis/selection.json.'''
    pdir = _pdir(project_id)
    ref = _reference(pdir) if use_reference else None
    res = SEL.select_clips(_index(project_id).load(), subject, target_duration, ref, max_uses_per_clip, avoid_clip_ids=avoid_clip_ids, require_relevance=require_relevance)
    SEL.save_selection(pdir, res)
    brief = lambda c: {k: c[k] for k in ("order", "candidate_id", "source_path", "in_point", "out_point", "score", "components", "reasons", "warnings") if k in c}  # noqa: E731
    return {"ok": bool(res["sequence"]), "total_duration": res["total_duration"], "target_duration": target_duration, "sequence": [brief(c) for c in res["sequence"]],
            "warnings": res["warnings"], "skipped": res["skipped"][:30], "used_reference": res["request"]["used_reference"]}


# ------------------------------------------------------------------ plan
def _manifest(pdir: Path) -> dict[str, Any] | None:
    return read_json(pdir / "assets_manifest.json", None)


def _validate(pdir: Path, plan: P.EditPlan) -> dict[str, Any]:
    return P.validate_plan(plan, read_json(analysis_dir(pdir) / "footage_index.json", None), _manifest(pdir))


@mcp.tool()
@guarded
def build_edit_plan(project_id: str, text_items: list[dict[str, Any]] | None = None, snap_to_music_beats: bool = False) -> dict[str, Any]:
    '''Build the edit plan (analysis/edit_plan.json) from the saved selection, the reference style, and the project's brief/target: clip order, exact in/out,
    timeline positions, transitions mix from the reference, crop to the target aspect, optional text items [{kind,text,start,end,position,...}].
    Run select_clips first. Returns validation. Replaces a previous draft (history is kept).'''
    pdir = _pdir(project_id)
    st = _wf().load_project(project_id)
    sel = read_json(analysis_dir(pdir) / "selection.json", None)
    if not sel:
        raise P.PlanError("No selection yet: run select_clips first.")
    ref = _reference(pdir)
    beats = None
    if snap_to_music_beats:
        cand = read_json(analysis_dir(pdir) / "audio_candidates.json", {}) or {}
        beats = next((c.get("onsets") for c in cand.values() if c.get("onsets")), None)
    plan = P.build_plan(project_id, st.brief, sel, ref, st.target_duration_seconds, st.aspect_ratio, st.target_resolution, st.target_fps, beats, text_items)
    try:
        prev = P.load_plan(pdir)
        plan.revision = prev.revision + 1
        plan.history = prev.history + [{"revision": plan.revision, "at": now_iso(), "change": "rebuilt from selection"}]
    except P.PlanError:
        pass
    P.save_plan(pdir, plan, None if plan.history else "created")
    return {"ok": True, "revision": plan.revision, "total_duration": plan.total_duration, "clips": [c.model_dump(mode="json") for c in plan.clips], "validation": _validate(pdir, plan)}


@mcp.tool()
@guarded
def get_edit_plan(project_id: str) -> dict[str, Any]:
    '''Return the current edit plan (clips with exact source in/out and timeline positions, audio, text, status, revision, history).'''
    return {"ok": True, "plan": P.load_plan(_pdir(project_id)).model_dump(mode="json")}


@mcp.tool()
@guarded
def validate_edit_plan(project_id: str) -> dict[str, Any]:
    '''Check the plan against the footage index and manifest: ranges inside sources, no gaps, files exist, unusable/duplicate shots, audio roles vs asset types,
    speech vs music conflicts, text inside the video. errors block approval; warnings are advice.'''
    pdir = _pdir(project_id)
    v = _validate(pdir, P.load_plan(pdir))
    return {"ok": v["valid"], **v}


@mcp.tool()
@guarded
def revise_edit_plan(project_id: str, operations: list[dict[str, Any]], note: str | None = None) -> dict[str, Any]:
    '''Edit the plan with operations (all-or-none; bumps the revision, back to draft). Ops: set_trim{id,in_s?,out_s?}, set_speed{id,speed}, move_clip{id,position},
    remove_clip{id}, insert_clip{position,id,source_path,in_s,out_s,...}, replace_clip{id_to_replace,id,source_path,in_s,out_s,...}, set_transition{id,transition{type,duration}},
    set_crop{id,crop{...}}, set_mute{id,mute}, add_audio{audio{...}}, set_audio{id,changes}, remove_audio{id}, add_text{text{...}}, set_text{id,changes}, remove_text{id}, set_target{target{...}}.
    Timeline positions are recomputed automatically.'''
    pdir = _pdir(project_id)
    old = P.load_plan(pdir)
    new = P.revise_plan(old, operations, note)
    P.save_plan(pdir, new)
    return {"ok": True, "revision": new.revision, "status": new.status, "total_duration": new.total_duration, "validation": _validate(pdir, new),
            "capcut_steps_for_the_change": P.plan_delta_steps(old, new)}


@mcp.tool()
@guarded
def approve_edit_plan(project_id: str) -> dict[str, Any]:
    '''Approve the current revision (only if it validates). Needed before leaving 3_collect_organize when the project requires a plan.'''
    pdir = _pdir(project_id)
    plan = P.load_plan(pdir)
    P.approve_plan(plan, _validate(pdir, plan))
    P.save_plan(pdir, plan)
    return {"ok": True, "revision": plan.revision, "status": plan.status}


@mcp.tool()
@guarded
def get_capcut_steps(project_id: str, since_revision: int | None = None) -> dict[str, Any]:
    '''Ordered CapCut steps for the plan, each with the observation that must be seen before it counts (then record_edit_operation with plan_item and
    capture_screen evidence). since_revision=N returns only the steps for what changed since revision N.'''
    pdir = _pdir(project_id)
    plan = P.load_plan(pdir)
    if since_revision is not None:
        old = P.EditPlan.model_validate(read_json(analysis_dir(pdir) / "plan_history" / f"plan_r{since_revision:03d}.json", None) or (_ for _ in ()).throw(P.PlanError(f"No saved revision {since_revision}.")))
        return {"ok": True, "revision": plan.revision, "steps": P.plan_delta_steps(old, plan)}
    return {"ok": True, "revision": plan.revision, "status": plan.status, "steps": P.capcut_steps(plan)}


# ------------------------------------------------------------------ audio
@mcp.tool()
@guarded
def suggest_music(project_id: str, limit: int = 5) -> dict[str, Any]:
    '''Build music search queries from the brief + reference style and search the configured providers (Jamendo). Returns ranked candidates from provider metadata
    only (a preview has not been measured yet): confirm with evaluate_audio_asset. If no provider key is set, returns the queries so you can search manually.'''
    pdir = _pdir(project_id)
    plan = P.load_plan(pdir)
    q = AS.music_queries(_wf().load_project(project_id).brief, _reference(pdir), plan)
    found, errors = [], {}
    for query in q["queries"][:3]:
        try:
            res = _mm().search(query, MediaType.MUSIC, None, limit, None, q["min_duration"], q["max_duration"])
            found += res["assets"]
        except Exception as exc:  # no provider/key configured or provider failure: report, do not hide
            errors[query] = str(exc)
    seen, cands = set(), []
    for a in found:
        key = (a["provider"], a["provider_id"])
        if key in seen:
            continue
        seen.add(key)
        ev = AS.evaluate_music(a, None, plan, _reference(pdir), q["moods"])
        cands.append({"provider": a["provider"], "provider_id": a["provider_id"], "title": a["title"], "author": a.get("author"), "duration_seconds": a.get("duration_seconds"),
                      "license": a.get("license"), "score_from_metadata": ev["score"], "warnings": ev["warnings"], "licence_flags": ev["licence_flags"]})
    return {"ok": bool(cands), "queries": q, "candidates": sorted(cands, key=lambda c: -c["score_from_metadata"])[:limit], "provider_errors": errors}


@mcp.tool()
@guarded
def evaluate_audio_asset(project_id: str, provider: str, provider_id: str, media_type: str = "music", slot_time: float | None = None,
                         slot_kind: str | None = None) -> dict[str, Any]:
    '''Download the asset's provider preview (resolved by id from the provider API), measure it (tempo, onsets, loudness, clipping) and score it against the plan.
    media_type=music: duration, tempo vs reference, cuts on beats (with a suggested start offset), mood, speech conflict, licence; use add_music_to_plan next.
    media_type=sfx: REQUIRES slot_time (seconds on the edit timeline; slot_kind whoosh|hit|pop optional): scores sound character, duration, timing/attack alignment,
    overlap with speech and music, repetition, licence, technical quality, and returns a suggested placement/trim/volume, blockers and attribution; use add_sfx_to_plan next.
    Stored for the add_* tools. Nothing is added to the plan here.'''
    pdir = _pdir(project_id)
    mt = MediaType(media_type.strip().lower())
    if mt not in (MediaType.MUSIC, MediaType.SFX):
        raise ValueError("media_type must be music or sfx.")
    plan = P.load_plan(pdir)
    slot = None
    if mt == MediaType.SFX:
        if slot_time is None:
            raise ValueError("slot_time is required for sfx (call suggest_sfx_slots for proposed times).")
        slot = AS.slot_for(plan, float(slot_time), slot_kind, _reference(pdir))
    _, _ = _need_ff()
    dl = _mm().download_by_id(project_id, provider, provider_id, mt)
    rec = dl["record"]
    prof = A.analyze_audio(rec["local_path"], _wf().config.ffmpeg_path, True)
    asset = _mm().get_asset_info(provider, provider_id, mt).model_dump(mode="json")
    if mt == MediaType.MUSIC:
        ev = AS.evaluate_music(asset, prof, plan, _reference(pdir), AS.music_queries(plan.brief, _reference(pdir), plan)["moods"])
    else:
        ev = AS.evaluate_sfx(asset, prof, slot, plan, asset_key=rec["canonical_key"])
    store = analysis_dir(pdir) / "audio_candidates.json"
    data = read_json(store, {}) or {}
    data[rec["canonical_key"]] = {"record": rec, "evaluation": ev, "onsets": prof.get("onsets"), "bpm": prof.get("bpm"), "evaluated_at": now_iso()}
    write_json(store, data)
    return {"ok": True, "canonical_key": rec["canonical_key"], "local_path": rec["local_path"], "media_type": rec["media_type"], "verification_level": rec["verification_level"],
            "analysis": {k: prof.get(k) for k in ("duration_seconds", "bpm", "bpm_confidence", "lufs", "true_peak_dbtp", "approx_rms_db", "clipped_sample_ratio", "silence_ratio")}, "evaluation": ev}


@mcp.tool()
@guarded
def add_music_to_plan(project_id: str, canonical_key: str) -> dict[str, Any]:
    '''Add an evaluated music track to the plan as role=music: start offset from the evaluation, fades, ducked under speech, attribution stored. Revises the plan.'''
    pdir = _pdir(project_id)
    data = read_json(analysis_dir(pdir) / "audio_candidates.json", {}) or {}
    if canonical_key not in data:
        raise KeyError(f"{canonical_key} (run evaluate_audio_asset first)")
    plan = P.load_plan(pdir)
    if str(data[canonical_key]["record"].get("media_type")) != "music":
        raise ValueError(f"{canonical_key} was evaluated as {data[canonical_key]['record'].get('media_type')}, not music; use add_sfx_to_plan for effects.")
    item = AS.music_plan_item(plan, data[canonical_key]["record"], data[canonical_key]["evaluation"])
    new = P.revise_plan(plan, [{"op": "add_audio", "audio": item.model_dump(mode="json")}], note=f"added music {canonical_key}")
    P.save_plan(pdir, new)
    return {"ok": True, "revision": new.revision, "audio": item.model_dump(mode="json"), "validation": _validate(pdir, new)}


@mcp.tool()
@guarded
def suggest_sfx_slots(project_id: str) -> dict[str, Any]:
    '''Propose where sound effects could be placed (transitions, hard cuts, text appearing), skipping speech, with a search query for each. Then suggest_sfx (search + metadata ranking for one slot),
    evaluate_audio_asset(media_type=sfx, slot_time=...), and add_sfx_to_plan. Slots are proposals only; nothing is added automatically.'''
    pdir = _pdir(project_id)
    return {"ok": True, "slots": AS.sfx_slots(P.load_plan(pdir), _reference(pdir))}


@mcp.tool()
@guarded
def suggest_sfx(project_id: str, slot_time: float, slot_kind: str | None = None, limit: int = 5) -> dict[str, Any]:
    '''Search Freesound for effects for ONE placement slot (a time from suggest_sfx_slots, or any time in the edit; slot_kind whoosh|hit|pop) and rank them from provider
    metadata only: character match, duration fit, licence, repetition and speech/music overlap at that time. Nothing is downloaded or added. Confirm a candidate with
    evaluate_audio_asset(media_type=sfx, slot_time=...) and add it with add_sfx_to_plan. Results with `blockers` (speech overlap, non-commercial licence) are listed but not recommended.'''
    pdir = _pdir(project_id)
    plan = P.load_plan(pdir)
    slot = AS.slot_for(plan, float(slot_time), slot_kind, _reference(pdir))
    res = _mm().search(slot["query"], MediaType.SFX, None, max(limit * 2, 8), None, None, float(slot.get("max_duration") or 1.5) * 4)
    seen, cands = set(), []
    for a in res["assets"]:
        if (a["provider"], a["provider_id"]) in seen:
            continue
        seen.add((a["provider"], a["provider_id"]))
        key = f"{a['provider'].lower()}:{a['provider_id']}:sfx"
        ev = AS.evaluate_sfx(a, None, slot, plan, asset_key=key)
        cands.append({"provider": a["provider"], "provider_id": a["provider_id"], "title": a["title"], "author": a.get("author"), "duration_seconds": a.get("duration_seconds"),
                      "license": a.get("license"), "score_from_metadata": ev["score"], "recommended": ev["recommended"], "components": ev["components"],
                      "reasons": ev["reasons"], "warnings": ev["warnings"], "blockers": ev["blockers"], "licence_flags": ev["licence_flags"]})
    cands.sort(key=lambda c: (bool(c["blockers"]), -c["score_from_metadata"]))
    return {"ok": bool(cands), "slot": slot, "candidates": cands[:limit], "provider_errors": res.get("provider_errors", {}),
            "note": "Scored from provider metadata before the preview was measured; run evaluate_audio_asset for the real analysis."}


@mcp.tool()
@guarded
def add_sfx_to_plan(project_id: str, canonical_key: str, timeline_start: float | None = None, in_s: float | None = None, out_s: float | None = None,
                    volume_db: float | None = None, allow_blocked: bool = False, override_reason: str | None = None) -> dict[str, Any]:
    '''Insert an evaluated sound effect (from evaluate_audio_asset with media_type=sfx) into the plan as role=sfx at timeline_start (default: the evaluation's suggestion),
    with the suggested trim and volume unless overridden. Rejects: an unevaluated or missing asset, a non-sfx asset, a time outside the edit, an invalid trim, and evaluations
    with blockers unless allow_blocked=true AND override_reason after review (both are recorded on the plan item as `overrides`). The final interval is re-checked at insertion against dialogue, voiceover and every clip whose source audio is unmuted, so a custom timeline_start cannot place an effect over speech even if the evaluation was safe; blockers that do not depend on position (e.g. a non-commercial licence) always carry over. Creates a new draft plan revision; the plan needs re-approval.'''
    pdir = _pdir(project_id)
    data = read_json(analysis_dir(pdir) / "audio_candidates.json", {}) or {}
    if canonical_key not in data:
        raise KeyError(f"{canonical_key} (run evaluate_audio_asset with media_type=sfx first)")
    plan = P.load_plan(pdir)
    ent = data[canonical_key]
    item = AS.sfx_plan_item(plan, ent["record"], ent["evaluation"], timeline_start=timeline_start, in_s=in_s, out_s=out_s, volume_db=volume_db, allow_blocked=allow_blocked, override_reason=override_reason)
    new = P.revise_plan(plan, [{"op": "add_audio", "audio": item.model_dump(mode="json")}], note=f"added sfx {canonical_key} at {item.timeline_start}s")
    P.save_plan(pdir, new)
    return {"ok": True, "revision": new.revision, "audio": item.model_dump(mode="json"), "validation": _validate(pdir, new),
            "next": "approve_edit_plan again, then follow get_capcut_steps for the new audio item."}


# ------------------------------------------------------------------ critique
@mcp.tool()
@guarded
def critique_export(project_id: str, export_path: str | None = None) -> dict[str, Any]:
    '''Inspect an exported (or draft-exported) video against the plan and record the result on the project. Checks duration/resolution/aspect, planned cut times,
    unplanned cuts, content at each planned moment (perceptual match to the source), black frames/gaps, freezes, pacing, audio (missing, clipping, loudness, silence),
    and text (OCR if installed). Each issue has a specific correction. UNVERIFIED items (e.g. music-vs-speech balance) are listed. A pass does not prove the edit is good.
    export_path defaults to the verified export of the project; draft exports (e.g. a low-effort export before the final) work too.'''
    pdir = _pdir(project_id)
    st = _wf().load_project(project_id)
    path = export_path or st.export_path
    if not path:
        raise ValueError("No export to critique: export from CapCut first (begin_export_operation ... verify_export), or pass export_path.")
    ff, fp = _need_ff()
    plan = P.load_plan(pdir)
    res = run_critique(pdir, plan, _resolve(pdir, path), ff, fp, _reference(pdir), read_json(analysis_dir(pdir) / "footage_index.json", None))
    _wf().record_critique(project_id, res)
    return {"ok": res["passed"], "passed": res["passed"], "summary": res["summary"], "blocking_issue_count": res["blocking_issue_count"], "issues": res["issues"],
            "unverified": res["unverified"], "checks": res["checks"], "saved_to": res["saved_to"],
            "next": "apply_critique_corrections for mechanical fixes, fix the rest in CapCut, roll back to 8_refine_corrections, re-export, critique again." if not res["passed"] else
                    "No blocking defect measured. Review the unverified items yourself before completing."}


@mcp.tool()
@guarded
def apply_critique_corrections(project_id: str, issue_ids: list[str] | None = None) -> dict[str, Any]:
    '''Turn the mechanical corrections of the last critique into a new plan revision (draft) and return the CapCut steps for exactly what changed; issues without a
    mechanical fix are returned as `manual`. Then perform the steps in CapCut (roll back to 8_refine_corrections first), re-export and run critique_export again.'''
    pdir = _pdir(project_id)
    files = sorted((analysis_dir(pdir) / "critiques").glob("critique_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise ValueError("No critique yet: run critique_export.")
    crit = read_json(files[-1], None)
    old = P.load_plan(pdir)
    new, manual = apply_corrections(old, crit, issue_ids)
    if new is not old:
        P.save_plan(pdir, new)
    return {"ok": True, "plan_changed": new is not old, "revision": new.revision, "validation": _validate(pdir, new),
            "capcut_steps": P.plan_delta_steps(old, new) if new is not old else [], "manual": [{"id": i["id"], "message": i["message"], "hint": i["correction"]["capcut_hint"]} for i in manual]}


@mcp.tool()
@guarded
def get_critique(project_id: str) -> dict[str, Any]:
    '''Return the most recent saved critique for the project.'''
    files = sorted((analysis_dir(_pdir(project_id)) / "critiques").glob("critique_*.json"), key=lambda p: p.stat().st_mtime)
    return {"ok": bool(files), "critique": read_json(files[-1], None) if files else None}


if __name__ == "__main__":
    mcp.run(transport="stdio")
