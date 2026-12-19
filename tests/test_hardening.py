'''Regression tests for the final audit corrections (export provenance, relevance, plan revision, SFX, annotation coverage).'''
from __future__ import annotations

import shutil
import time

import pytest

from core.models import OperationStatus
from core.workflow import WorkflowStateError
from tests.test_all import TINY_AV, _shot, needs_ffprobe
from tests.test_audit_fixes import _at_export_stage


# ------------------------------------------------------------------ 1. export provenance
@needs_ffprobe
def test_export_destination_is_stored_as_structured_data(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op = wf.begin_export_operation(pid, "exports/final.mp4")
    assert op.expected_destination == str((wf.project_dir(pid) / "exports" / "final.mp4").resolve())
    assert op.expected_destination_kind == "file"
    d = wf.begin_export_operation(pid, str(wf.project_dir(pid) / "exports"))
    assert d.expected_destination_kind == "directory"
    persisted = next(o for o in wf.load_project(pid).operations if o.operation_id == op.operation_id)
    assert persisted.expected_destination == op.expected_destination


@needs_ffprobe
def test_export_written_to_a_different_path_is_rejected(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op = wf.begin_export_operation(pid, "exports/final.mp4")
    time.sleep(0.01)
    other = wf.project_dir(pid) / "exports" / "something_else.mp4"
    shutil.copy(TINY_AV, other)
    wf.verify_operation(pid, op.operation_id, "dialog", [_shot(wf, pid)["relative_path"]])
    res = wf.verify_project_export(pid, other, stable_seconds=0, export_operation_id=op.operation_id)
    assert not res["export_verified"] and any("recorded as going to" in p for p in res["problems"])


@needs_ffprobe
def test_directory_destination_accepts_file_inside_and_rejects_elsewhere(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    folder = wf.project_dir(pid) / "exports"
    op = wf.begin_export_operation(pid, str(folder))
    time.sleep(0.01)
    inside, outside = folder / "named_by_capcut.mp4", wf.project_dir(pid) / "elsewhere.mp4"
    shutil.copy(TINY_AV, inside); shutil.copy(TINY_AV, outside)
    wf.verify_operation(pid, op.operation_id, "dialog", [_shot(wf, pid)["relative_path"]])
    assert wf.verify_project_export(pid, inside, stable_seconds=0, export_operation_id=op.operation_id)["export_verified"]
    bad = wf.verify_project_export(pid, outside, stable_seconds=0, export_operation_id=op.operation_id)
    assert not bad["export_verified"] and any("folder" in p for p in bad["problems"])


@needs_ffprobe
def test_unverified_export_operation_is_rejected(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op = wf.begin_export_operation(pid, "exports/final.mp4")
    assert op.status == OperationStatus.EXECUTED_UNVERIFIED
    time.sleep(0.01)
    exp = wf.project_dir(pid) / "exports" / "final.mp4"
    shutil.copy(TINY_AV, exp)
    res = wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)
    assert not res["export_verified"] and any("not verified" in p for p in res["problems"])
    with pytest.raises(WorkflowStateError):
        wf.advance_stage(pid, __import__("core.models", fromlist=["WorkflowStage"]).WorkflowStage.COMPLETED)


@needs_ffprobe
def test_operation_missing_structured_destination_is_rejected(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op = wf.record_operation(pid, "export", "Export from CapCut -> exports/final.mp4")  # description only: not trusted
    time.sleep(0.01)
    exp = wf.project_dir(pid) / "exports" / "final.mp4"
    shutil.copy(TINY_AV, exp)
    wf.verify_operation(pid, op.operation_id, "dialog", [_shot(wf, pid)["relative_path"]])
    res = wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)
    assert not res["export_verified"] and any("structured destination" in p for p in res["problems"])


# ------------------------------------------------------------------ 2. evidence-based relevance
import hashlib
import json
from pathlib import Path

from core import selection as SEL
from core.analysis.footage import FootageIndex
from tests.test_analysis import FFMPEG, FFPROBE, _proj, media, needs_ff  # noqa: F401  (media is a fixture)


def _indexed_with_provider_title(media, tmp_path, title="Dog running on the beach", **extra):
    pdir = _proj(tmp_path)
    f = media["make"](pdir / "assets/footage/dog_running.mp4", [("testsrc2", 2.5)], audio=None)
    entry = {"sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "canonical_key": "pexels:1", "provider": "pexels",
             "provider_id": "1", "title": title, "media_type": "video", "local_path": str(f), **extra}
    (pdir / "assets_manifest.json").write_text(json.dumps({"assets": [entry]}))
    fi = FootageIndex(pdir, FFMPEG, FFPROBE)
    return fi, fi.index_clip(f)


@needs_ff
def test_provider_title_cannot_qualify_an_unannotated_clip(media, tmp_path):
    fi, rec = _indexed_with_provider_title(media, tmp_path, description="a dog running", tags="dog, running")
    res = SEL.select_clips(fi.load(), "dog running", target_duration=2.0, require_relevance=True)
    assert res["sequence"] == [], "title/description/tags/filename must never make a clip eligible"
    cand = res["candidates"][0]
    assert cand["eligibility"] == "metadata_only" and cand["components"]["relevance"] == 0.0
    assert any("metadata, not content" in w for w in cand["warnings"])
    assert any("Nothing was selected" in w and "metadata" in w for w in res["warnings"])


@needs_ff
def test_content_annotation_qualifies_and_metadata_is_only_supplementary(media, tmp_path):
    fi, rec = _indexed_with_provider_title(media, tmp_path)
    fi.annotate(rec["clip_id"], 0, 2.5, "a dog running along the shore", tags=["dog"], framing="good")
    res = SEL.select_clips(fi.load(), "dog running", target_duration=2.0)
    item = res["sequence"][0]
    assert item["eligibility"] == "content_evidence" and item["components"]["relevance"] > 0
    assert any("annotation" in r for r in item["reasons"]) and any("supplementary" in r for r in item["reasons"])
    # an annotation about something else makes the shot "inspected, not relevant", not eligible through the title
    fi2, rec2 = _indexed_with_provider_title(media, tmp_path / "b")
    fi2.annotate(rec2["clip_id"], 0, 2.5, "an empty parking lot", tags=["car"])
    res2 = SEL.select_clips(fi2.load(), "dog running", target_duration=2.0)
    assert res2["sequence"] == [] and any("inspected" in w for w in res2["candidates"][0]["warnings"])
    assert res2["candidates"][0]["needs_annotation"] is False


@needs_ff
def test_require_relevance_false_still_reports_metadata_only(media, tmp_path):
    fi, _ = _indexed_with_provider_title(media, tmp_path)
    res = SEL.select_clips(fi.load(), "dog running", target_duration=2.0, require_relevance=False)
    assert res["sequence"] and res["sequence"][0]["eligibility"] == "metadata_only"
    assert any("metadata, not content" in w for w in res["sequence"][0]["warnings"])


# ------------------------------------------------------------------ 3. plan revision validation
from core import planner as P
from tests.test_analysis import _plan


def _with_audio_and_text(tmp_path):
    plan, src = _plan(tmp_path)
    mus = tmp_path / "m.mp3"; mus.write_bytes(b"0" * 100)
    plan.audio.append(P.PlanAudio(id="a1", role="music", source=P.AudioSource(kind="file", path=str(mus)), volume_db=-12, out_s=2.0))
    plan.text.append(P.PlanText(id="t1", text="Hello", start=0.0, end=1.0))
    return plan


def test_set_audio_stores_validated_coerced_instances(tmp_path):
    plan = _with_audio_and_text(tmp_path)
    new = P.revise_plan(plan, [{"op": "set_audio", "id": "a1", "changes": {"volume_db": "-6", "fade_in": "0.5",
                                                                           "source": {"kind": "file", "path": "/x/y.mp3"}}}])
    a = new.audio[0]
    assert a.volume_db == -6.0 and isinstance(a.volume_db, float) and isinstance(a.fade_in, float)
    assert isinstance(a.source, P.AudioSource) and a.source.path == "/x/y.mp3"
    assert plan.audio[0].volume_db == -12, "original untouched"


def test_set_text_stores_validated_coerced_instances(tmp_path):
    plan = _with_audio_and_text(tmp_path)
    new = P.revise_plan(plan, [{"op": "set_text", "id": "t1", "changes": {"start": "0.25", "end": "1.5", "kind": "title"}}])
    t = new.text[0]
    assert (t.start, t.end, t.kind) == (0.25, 1.5, "title") and isinstance(t.start, float)


@pytest.mark.parametrize("op", [
    {"op": "set_audio", "id": "a1", "changes": {"volume_db": "loud"}},
    {"op": "set_audio", "id": "a1", "changes": {"role": "narrator"}},
    {"op": "set_audio", "id": "a1", "changes": {"volume": -3}},            # typo'd field is rejected, not dropped
    {"op": "set_audio", "id": "a1", "changes": {"id": "other"}},
    {"op": "set_audio", "id": "a1", "changes": {"source": {"kind": "bogus"}}},
    {"op": "set_text", "id": "t1", "changes": {"position": "diagonal"}},
    {"op": "set_text", "id": "t1", "changes": {"start": "soon"}},
    {"op": "set_text", "id": "t1", "changes": {}},
    {"op": "set_speed", "id": "c1", "speed": 0},
    {"op": "set_speed", "id": "c1", "speed": "fast"},
    {"op": "set_trim", "id": "c1", "out_s": "x"},
    {"op": "set_mute", "id": "c1", "mute": "maybe"},
    {"op": "move_clip", "id": "c1", "position": 1.5},
    {"op": "set_crop", "id": "c1", "crop": {"mode": "zoom"}},
    {"op": "insert_clip", "id": "c1", "source_path": "/a", "in_s": 0, "out_s": 1},   # duplicate id
])
def test_invalid_revisions_raise_plan_error_and_change_nothing(tmp_path, op):
    plan = _with_audio_and_text(tmp_path)
    before = plan.model_dump()
    good = {"op": "set_trim", "id": "c2", "out_s": 1.0}
    with pytest.raises(P.PlanError):
        P.revise_plan(plan, [good, op])          # a valid op BEFORE the bad one must not leak out
    assert plan.model_dump() == before


def test_string_booleans_are_parsed_not_truthy(tmp_path):
    plan = _with_audio_and_text(tmp_path)
    assert P.revise_plan(plan, [{"op": "set_mute", "id": "c1", "mute": "false"}]).clips[0].mute_source_audio is False
    assert P.revise_plan(plan, [{"op": "set_mute", "id": "c1", "mute": False}]).clips[0].mute_source_audio is False


# ------------------------------------------------------------------ 4. SFX evaluation and insertion
from core import audio_selection as AS


def _sfx_asset(**kw):
    return {"provider": "freesound", "provider_id": "7", "title": "Fast whoosh transition", "author": "A", "license": "https://creativecommons.org/publicdomain/zero/1.0/",
            "source_url": "u", "duration_seconds": 1.0, "tags": ["whoosh", "swish"], **kw}


def _sfx_plan(tmp_path, with_speech=False, with_music=False):
    plan, src = _plan(tmp_path, clips=3)           # 3 clips of 1.5 s = 4.5 s, cuts at 1.5 and 3.0
    plan.target.duration_seconds = 4.5
    if with_speech:
        plan.clips[2].mute_source_audio = False
    if with_music:
        m = tmp_path / "m.mp3"; m.write_bytes(b"0" * 50)
        plan.audio.append(P.PlanAudio(id="m1", role="music", source=P.AudioSource(kind="file", path=str(m)), out_s=4.5))
    return plan


def _sfx_file(tmp_path, name="fx.mp3"):
    f = tmp_path / name; f.write_bytes(b"0" * 64)
    return {"local_path": str(f), "media_type": "sfx", "canonical_key": "freesound:7:sfx", "duration_seconds": 1.0}


def test_sfx_scoring_is_explainable_and_prefers_matching_character(tmp_path):
    plan = _sfx_plan(tmp_path)
    slot = {"time": 1.5, "kind": "whoosh", "query": "whoosh transition", "reason": "dissolve into c2"}
    good = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, slot, plan, asset_key="freesound:7:sfx")
    bad = AS.evaluate_sfx(_sfx_asset(title="Forest ambience", tags=["birds"], duration_seconds=30.0), {"duration_seconds": 30.0, "approx_rms_db": -20}, slot, plan)
    assert good["score"] > bad["score"] and good["recommended"] and not bad["recommended"]
    assert set(good["components"]) == set(AS.SFX_WEIGHTS) and good["reasons"] and any("longer than" in w for w in bad["warnings"])
    assert 0 < good["suggested"]["timeline_start"] < 1.5, "a whoosh starts before the cut so its peak lands on it"
    assert good["suggested"]["out_s"] <= 1.5 + 1e-6 and good["suggested"]["volume_db"] <= -10
    assert good["attribution"] and "attribution_required" not in good["licence_flags"], "CC0 needs no attribution"


def test_sfx_timing_uses_measured_attack_and_trims_leading_silence(tmp_path):
    plan = _sfx_plan(tmp_path)
    slot = {"time": 1.5, "kind": "hit", "query": "impact", "reason": "hard cut into c2"}
    ev = AS.evaluate_sfx(_sfx_asset(title="Deep impact", tags=["impact"]), {"duration_seconds": 1.0, "onsets": [0.4], "approx_rms_db": -20}, slot, plan)
    assert ev["suggested"]["in_s"] == pytest.approx(0.38) and any("lead-in" in w for w in ev["warnings"])
    ev2 = AS.evaluate_sfx(_sfx_asset(title="Deep impact", tags=["impact"]), {"duration_seconds": 1.0, "onsets": [0.05], "approx_rms_db": -20}, slot, plan)
    assert ev2["suggested"]["timeline_start"] == pytest.approx(1.45)


def test_sfx_over_speech_is_blocked_and_music_lowers_volume(tmp_path):
    slot = {"time": 3.2, "kind": "hit", "query": "impact", "reason": "r"}
    speech = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, slot, _sfx_plan(tmp_path, with_speech=True))
    assert speech["blockers"] and not speech["recommended"] and speech["components"]["mix"] == 0.0
    music = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, {**slot, "time": 1.5}, _sfx_plan(tmp_path / "x", with_music=True)) \
        if (tmp_path / "x").mkdir() is None else None
    plain = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, {**slot, "time": 1.5}, _sfx_plan(tmp_path / "y")) \
        if (tmp_path / "y").mkdir() is None else None
    assert music["suggested"]["volume_db"] < plain["suggested"]["volume_db"]


def test_sfx_repetition_licence_and_missing_metadata_are_reported(tmp_path):
    plan = _sfx_plan(tmp_path)
    rec = _sfx_file(tmp_path)
    plan.audio.append(AS.sfx_plan_item(plan, rec, timeline_start=1.5, out_s=1.0))
    slot = {"time": 3.0, "kind": "whoosh", "query": "whoosh", "reason": "r"}
    again = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, slot, plan, asset_key="freesound:7:sfx")
    assert again["components"]["repetition"] < 0.5 and any("already used" in w for w in again["warnings"])
    close = AS.evaluate_sfx(_sfx_asset(), None, {**slot, "time": 1.9}, plan)
    assert any("within" in w for w in close["warnings"]) and close["evaluated_with_audio_analysis"] is False
    nc = AS.evaluate_sfx(_sfx_asset(license="CC BY-NC 3.0 https://creativecommons.org/licenses/by-nc/3.0/"), {"duration_seconds": 1.0}, slot, plan)
    assert "non_commercial" in nc["licence_flags"] and nc["blockers"] and not nc["recommended"]
    none = AS.evaluate_sfx(_sfx_asset(license=None), {"duration_seconds": 1.0}, slot, plan)
    assert "licence_unknown" in none["licence_flags"] and none["components"]["licence"] < 0.5


def test_sfx_insertion_builds_valid_plan_item_with_defaults_and_metadata(tmp_path):
    plan = _sfx_plan(tmp_path)
    rec = _sfx_file(tmp_path)
    ev = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, {"time": 1.5, "kind": "whoosh", "query": "whoosh", "reason": "dissolve into c2"}, plan)
    item = AS.sfx_plan_item(plan, rec, ev)
    assert item.role == "sfx" and item.id == "s1" and item.timeline_start == ev["suggested"]["timeline_start"]
    assert item.out_s > item.in_s and item.volume_db == ev["suggested"]["volume_db"]
    assert item.attribution["text"] and "dissolve into c2" in item.reason and item.source.asset_key == "freesound:7:sfx"
    new = P.revise_plan(plan, [{"op": "add_audio", "audio": item.model_dump(mode="json")}])
    assert new.audio[-1].id == "s1" and new.status == "draft"
    assert not P.validate_plan(new, None, {"assets": [{"local_path": rec["local_path"], "canonical_key": "freesound:7:sfx", "media_type": "sfx"}]})["errors"]
    over = AS.sfx_plan_item(plan, rec, ev, timeline_start=1.2, volume_db=-3, out_s=0.5)
    assert (over.timeline_start, over.volume_db, over.out_s) == (1.2, -3.0, 0.5)


@pytest.mark.parametrize("kwargs, message", [
    ({"timeline_start": 99.0}, "outside the edit"),
    ({"timeline_start": -1.0}, "outside the edit"),
    ({"timeline_start": 1.0, "in_s": 0.8, "out_s": 0.5}, "invalid trim"),
    ({"timeline_start": 1.0, "out_s": 5.0}, "beyond the end"),
    ({"timeline_start": 4.5, "out_s": 0.5}, "no room"),
])
def test_sfx_insertion_rejects_invalid_timing_and_trim(tmp_path, kwargs, message):
    plan = _sfx_plan(tmp_path)
    with pytest.raises(P.PlanError, match=message):
        AS.sfx_plan_item(plan, _sfx_file(tmp_path), None, **kwargs)


def test_sfx_insertion_rejects_missing_wrong_type_and_blocked(tmp_path):
    plan = _sfx_plan(tmp_path)
    with pytest.raises(P.PlanError, match="missing"):
        AS.sfx_plan_item(plan, {"local_path": str(tmp_path / "nope.mp3"), "media_type": "sfx"}, None, timeline_start=1.0, out_s=0.5)
    with pytest.raises(P.PlanError, match="missing"):
        AS.sfx_plan_item(plan, {"media_type": "sfx"}, None, timeline_start=1.0, out_s=0.5)
    music = {**_sfx_file(tmp_path), "media_type": "music"}
    with pytest.raises(P.PlanError, match="not sfx"):
        AS.sfx_plan_item(plan, music, None, timeline_start=1.0, out_s=0.5)
    with pytest.raises(P.PlanError, match="timeline_start is required"):
        AS.sfx_plan_item(plan, _sfx_file(tmp_path), None)
    blocked = {"blockers": ["licence restricts commercial use"], "suggested": {"timeline_start": 1.0, "out_s": 0.5}}
    with pytest.raises(P.PlanError, match="blocking"):
        AS.sfx_plan_item(plan, _sfx_file(tmp_path), blocked)
    assert AS.sfx_plan_item(plan, _sfx_file(tmp_path), blocked, allow_blocked=True).role == "sfx"


def test_slot_for_snaps_to_proposed_slots_or_makes_a_custom_one(tmp_path):
    plan = _sfx_plan(tmp_path)
    assert AS.slot_for(plan, 1.6)["reason"].startswith("hard cut") or AS.slot_for(plan, 1.6)["kind"] in AS.SFX_KINDS
    custom = AS.slot_for(plan, 2.2, "pop")
    assert custom["kind"] == "pop" and custom["reason"].startswith("custom")
    with pytest.raises(P.PlanError):
        AS.slot_for(plan, 50.0)
    with pytest.raises(P.PlanError):
        AS.slot_for(plan, 2.2, "explosion")


def test_mcp_sfx_tools_review_flow_and_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVE_WORKSPACE_DIR", str(tmp_path / "ws"))
    from mcp_servers import analysis_tools_server as an, workflow_tools_server as wfs
    from core.analysis.common import analysis_dir, write_json
    for mod in (an, wfs):
        monkeypatch.setattr(mod, "_WF", None)
    wfs.init_edit_project("Demo", "brief", project_id="demo")
    pdir = tmp_path / "ws" / "projects" / "demo"
    src = pdir / "assets/footage/a.mp4"; src.write_bytes(b"0" * 100)
    plan = P.EditPlan(project_id="demo", target=P.Target(resolution="72x128"))
    plan.clips = [P.PlanClip(id="c1", source_path=str(src), in_s=0, out_s=2.0), P.PlanClip(id="c2", source_path=str(src), in_s=0, out_s=2.0)]
    P.ripple(plan); P.save_plan(pdir, plan, "t")
    # not evaluated yet -> actionable error from the tool wrapper, plan untouched
    res = an.add_sfx_to_plan("demo", "freesound:7:sfx")
    assert res["ok"] is False and "evaluate_audio_asset" in (res.get("error") or res.get("hint") or str(res))
    fx = pdir / "assets/sfx"; fx.mkdir(parents=True, exist_ok=True)
    rec = _sfx_file(fx)
    ev = AS.evaluate_sfx(_sfx_asset(), {"duration_seconds": 1.0, "approx_rms_db": -20}, {"time": 2.0, "kind": "whoosh", "query": "whoosh", "reason": "cut into c2"}, plan)
    write_json(analysis_dir(pdir) / "audio_candidates.json", {"freesound:7:sfx": {"record": rec, "evaluation": ev}})
    # sfx evaluated records cannot be added as music
    assert an.add_music_to_plan("demo", "freesound:7:sfx")["ok"] is False
    # invalid timing is refused and the plan is unchanged
    assert an.add_sfx_to_plan("demo", "freesound:7:sfx", timeline_start=99.0)["ok"] is False
    assert P.load_plan(pdir).revision == 1 and not P.load_plan(pdir).audio
    ok = an.add_sfx_to_plan("demo", "freesound:7:sfx")
    assert ok["ok"] and ok["revision"] == 2 and ok["audio"]["role"] == "sfx"
    assert P.load_plan(pdir).status == "draft" and P.load_plan(pdir).audio[0].attribution["text"]
    # a missing file is refused
    Path(rec["local_path"]).unlink()
    assert an.add_sfx_to_plan("demo", "freesound:7:sfx", timeline_start=1.0, out_s=0.5)["ok"] is False
    # sfx evaluation needs a slot time, and suggest_sfx rejects times outside the edit
    assert an.evaluate_audio_asset("demo", "freesound", "7", "sfx")["ok"] is False
    assert an.suggest_sfx("demo", 99.0)["ok"] is False


def test_mcp_suggest_sfx_ranks_without_adding(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVE_WORKSPACE_DIR", str(tmp_path / "ws"))
    from mcp_servers import analysis_tools_server as an, workflow_tools_server as wfs
    for mod in (an, wfs):
        monkeypatch.setattr(mod, "_WF", None)
    wfs.init_edit_project("Demo", "brief", project_id="demo")
    pdir = tmp_path / "ws" / "projects" / "demo"
    src = pdir / "assets/footage/a.mp4"; src.write_bytes(b"0" * 100)
    plan = P.EditPlan(project_id="demo", target=P.Target(resolution="72x128"))
    plan.clips = [P.PlanClip(id="c1", source_path=str(src), in_s=0, out_s=2.0), P.PlanClip(id="c2", source_path=str(src), in_s=0, out_s=2.0)]
    P.ripple(plan); P.save_plan(pdir, plan, "t")

    class FakeMM:
        def search(self, *a, **k):
            return {"assets": [_sfx_asset(provider_id="1"), _sfx_asset(provider_id="2", title="Rainforest", tags=["birds"], duration_seconds=40.0),
                               _sfx_asset(provider_id="1")], "provider_errors": {}}
    monkeypatch.setattr(an, "_MM", FakeMM())
    res = an.suggest_sfx("demo", 2.0, "whoosh")
    assert res["ok"] and [c["provider_id"] for c in res["candidates"]] == ["1", "2"], "deduplicated and ranked"
    assert res["candidates"][0]["score_from_metadata"] > res["candidates"][1]["score_from_metadata"] and res["candidates"][0]["reasons"]
    assert not P.load_plan(pdir).audio, "suggestions are never added automatically"


# ------------------------------------------------------------------ 5. systematic annotation
from PIL import Image as _Image


def _synthetic_index(tmp_path, clips=(("c1", 30), ("c2", 5)), with_thumbs=("c2",)):
    '''A footage index built by hand (no ffmpeg needed): `n` one-second shots per clip. Some keyframes are real images, the rest are
    missing on purpose to prove that a shot without a keyframe still gets a tile.'''
    pdir = tmp_path / "proj"; (pdir / "assets/footage").mkdir(parents=True)
    fi = FootageIndex(pdir, None, None)
    data = {"schema_version": 1, "duplicates": [], "clips": {}}
    for cid, n in clips:
        shots = []
        for i in range(n):
            sh = {"index": i, "start": float(i), "end": float(i + 1), "usable": True, "flags": [], "mean_motion": 0.01}
            if cid in with_thumbs:
                rel = f"analysis/thumbs/{cid}/s{i}.jpg"
                (pdir / rel).parent.mkdir(parents=True, exist_ok=True)
                _Image.new("RGB", (90, 160), (30 * i % 255, 80, 120)).save(pdir / rel)
                sh["thumbnail"] = rel
            shots.append(sh)
        shots[-1]["usable"], shots[-1]["flags"] = False, ["black"]           # one unusable shot per clip
        data["clips"][cid] = {"clip_id": cid, "path": f"/media/{cid}.mp4", "duration_seconds": float(n), "usable": True, "shots": shots,
                              "annotations": [], "inspected": {}, "transcript": None, "probe": {}, "manifest": None}
    fi._save(data)
    return fi


def test_contact_sheets_cover_every_shot_in_ordered_pages(tmp_path):
    fi = _synthetic_index(tmp_path)
    first = fi.contact_sheet_page(None, 1, per_page=12)
    assert first["total_shots"] == 35 and first["total_pages"] == 3 and first["next_page"] == 2 and first["shots_on_page"] == 12
    seen, page, res = [], 1, first
    while True:
        seen += [(t["clip_id"], t["shot_index"]) for t in res["tiles"]]
        assert Path(res["path"]).is_file() and _Image.open(res["path"]).width > 0
        if res["next_page"] is None:
            break
        page = res["next_page"]
        res = fi.contact_sheet_page(None, page, per_page=12)
    expected = [("c1", i) for i in range(30)] + [("c2", i) for i in range(5)]
    assert seen == expected, "every shot appears exactly once, in clip/shot order, with none silently dropped"
    assert res["page"] == res["total_pages"] == 3 and "last page" in res["next_call"]
    t0 = first["tiles"][0]
    assert t0["clip_id"] == "c1" and (t0["start"], t0["end"]) == (0.0, 1.0) and t0["source_path"] == "/media/c1.mp4"


def test_contact_sheet_page_errors_and_single_clip_scope(tmp_path):
    fi = _synthetic_index(tmp_path)
    one = fi.contact_sheet_page("c2", 1, per_page=12)
    assert one["total_pages"] == 1 and one["next_page"] is None and [t["shot_index"] for t in one["tiles"]] == [0, 1, 2, 3, 4]
    assert fi.contact_sheet("c2").is_file()
    with pytest.raises(ValueError, match="beyond"):
        fi.contact_sheet_page("c2", 9)
    with pytest.raises(ValueError):
        fi.contact_sheet_page("c2", 0)
    with pytest.raises(KeyError):
        fi.contact_sheet_page("nope")


def test_annotation_is_linked_to_clip_shot_and_range_and_persists(tmp_path):
    fi = _synthetic_index(tmp_path)
    ann = fi.annotate("c1", description="a dog running", shot_index=3, tags=["dog"])
    assert (ann["start"], ann["end"], ann["shots"], ann["source_path"]) == (3.0, 4.0, [3], "/media/c1.mp4")
    wide = fi.annotate("c1", 5.0, 8.0, "a crowd walking")
    assert wide["shots"] == [5, 6, 7]
    reloaded = FootageIndex(tmp_path / "proj", None, None).load()["clips"]["c1"]["annotations"]
    assert [a["id"] for a in reloaded] == ["a1", "a2"] and reloaded[0]["description"] == "a dog running"
    with pytest.raises(ValueError):
        fi.annotate("c1", shot_index=99, description="x")
    with pytest.raises(ValueError, match="Give start and end"):
        fi.annotate("c1", description="x")


def test_duplicate_annotations_are_not_added_and_updates_are_in_place(tmp_path):
    fi = _synthetic_index(tmp_path)
    a1 = fi.annotate("c1", description="A dog  running", shot_index=3)
    again = fi.annotate("c1", 3.02, 4.0, "a dog running")          # same text (case/space-insensitive), same range within tolerance
    assert again["duplicate"] is True and again["id"] == a1["id"]
    assert len(fi.load()["clips"]["c1"]["annotations"]) == 1
    other = fi.annotate("c1", description="a cat sleeping", shot_index=3)
    assert other["duplicate"] is False and len(fi.load()["clips"]["c1"]["annotations"]) == 2
    fixed = fi.annotate("c1", description="a dog and a cat", shot_index=3, annotation_id=a1["id"])
    anns = fi.load()["clips"]["c1"]["annotations"]
    assert fixed["id"] == a1["id"] and fixed["revisions"] == 1 and len(anns) == 2 and anns[0]["description"] == "a dog and a cat"
    with pytest.raises(KeyError):
        fi.annotate("c1", description="x", shot_index=3, annotation_id="a99")


def test_uninspected_differs_from_inspected_with_nothing_relevant(tmp_path):
    fi = _synthetic_index(tmp_path)
    cov = fi.coverage("c2")
    assert cov["totals"]["uninspected"] == 4 and cov["totals"]["usable_shots"] == 4 and not cov["complete"]      # shot 4 is black: needs no inspection
    fi.annotate("c2", description="a beach", shot_index=0)
    fi.mark_inspected("c2", [1, 2], "empty parking lot, no subject")
    cov = fi.coverage("c2")
    states = {r["index"]: r["status"] for r in cov["clips"][0]["shots"]}
    assert states == {0: "annotated", 1: "inspected_nothing_relevant", 2: "inspected_nothing_relevant", 3: "uninspected", 4: "uninspected"}
    assert [n["shot_index"] for n in cov["next_to_inspect"]] == [3] and not cov["complete"]
    assert cov["clips"][0]["shots"][1]["inspection_note"] == "empty parking lot, no subject"
    fi.mark_inspected("c2", [3], "blurry sky")
    assert fi.coverage("c2")["complete"] is True, "unusable shots do not block completeness"
    # annotating a previously 'nothing relevant' shot supersedes the mark
    fi.annotate("c2", description="a parked car", shot_index=1)
    assert fi.coverage("c2")["clips"][0]["shots"][1]["status"] == "annotated"


def test_mark_inspected_validates_and_skips_annotated(tmp_path):
    fi = _synthetic_index(tmp_path)
    fi.annotate("c2", description="a beach", shot_index=0)
    with pytest.raises(ValueError, match="note is required"):
        fi.mark_inspected("c2", [1], " ")
    with pytest.raises(ValueError, match="Unknown shot"):
        fi.mark_inspected("c2", [42], "nothing here")
    res = fi.mark_inspected("c2", [0, 1], "nothing relevant")
    assert res["marked"] == [1] and res["skipped"][0]["shot_index"] == 0


def test_partial_annotation_does_not_count_as_complete_and_transcripts_do_not_count(tmp_path):
    fi = _synthetic_index(tmp_path)
    fi.annotate("c2", 0.0, 0.2, "a flash of light")                         # 20% of shot 0 only
    fi.set_transcript("c2", [{"start": 1.0, "end": 2.0, "text": "hello there"}], "imported")
    st = {r["index"]: r["status"] for r in fi.coverage("c2")["clips"][0]["shots"]}
    assert st[0] == "partially_annotated" and st[1] == "uninspected", "speech is not visual inspection"


def test_technical_metrics_never_create_annotations(tmp_path):
    fi = _synthetic_index(tmp_path)
    assert fi.load()["clips"]["c1"]["annotations"] == [] and fi.coverage()["totals"]["annotated"] == 0
    fi.contact_sheet_page(None, 1)               # viewing sheets does not annotate or mark anything
    assert fi.coverage()["totals"]["annotated"] == 0 and fi.coverage()["totals"]["inspected_nothing_relevant"] == 0


def test_selection_distinguishes_uninspected_from_inspected_not_relevant(tmp_path):
    fi = _synthetic_index(tmp_path, clips=(("c1", 4),), with_thumbs=())
    fi.mark_inspected("c1", [0], "an empty hallway")
    fi.annotate("c1", description="a dog running", shot_index=1)
    res = SEL.select_clips(fi.load(), "dog", target_duration=1.0, min_seg_seconds=0.3)
    by = {c["shot_index"]: c for c in res["candidates"]}
    assert any("nothing relevant" in w for w in by[0]["warnings"]) and by[0]["needs_annotation"] is False
    assert by[2]["needs_annotation"] is True and by[1]["eligibility"] == "content_evidence"


def test_mcp_paging_and_annotation_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVE_WORKSPACE_DIR", str(tmp_path / "ws"))
    from mcp_servers import analysis_tools_server as an, workflow_tools_server as wfs
    for mod in (an, wfs):
        monkeypatch.setattr(mod, "_WF", None)
    wfs.init_edit_project("Demo", "brief", project_id="demo")
    pdir = tmp_path / "ws" / "projects" / "demo"
    fi = _synthetic_index(tmp_path / "src")
    (pdir / "analysis").mkdir(exist_ok=True)
    shutil.copytree(tmp_path / "src" / "proj" / "analysis", pdir / "analysis", dirs_exist_ok=True)
    r1 = an.make_contact_sheet("demo", None, 1, 12)
    assert r1["ok"] and r1["total_pages"] == 3 and r1["next_page"] == 2 and "page=2" in r1["next_call"] and len(r1["tiles"]) == 12
    todo = an.make_contact_sheet("demo", "c2", 1, 12, True)
    assert [t["shot_index"] for t in todo["tiles"]] == [0, 1, 2, 3]
    a = an.annotate_footage("demo", "c2", description="a beach", shot_index=0)
    assert a["ok"] and a["annotation"]["shots"] == [0] and a["duplicate"] is False
    assert an.annotate_footage("demo", "c2", description="a beach", shot_index=0)["duplicate"] is True
    m = an.mark_shots_inspected("demo", "c2", [1], "empty road")
    assert m["ok"] and m["marked"] == [1]
    cov = an.get_annotation_coverage("demo", "c2")
    assert cov["ok"] and not cov["complete"] and [n["shot_index"] for n in cov["next_to_inspect"]] == [2, 3]
    assert an.annotate_footage("demo", "c2", description="", shot_index=2)["ok"] is False
    assert an.make_contact_sheet("demo", "nope")["ok"] is False


# ------------------------------------------------------------------ 6. integration: critique -> revision -> correction steps
def test_revision_after_critique_yields_steps_for_exactly_what_changed(tmp_path):
    plan = _sfx_plan(tmp_path)
    plan.status = "approved"
    rec = _sfx_file(tmp_path)
    sfx = AS.sfx_plan_item(plan, rec, None, timeline_start=1.5, out_s=0.8)
    new = P.revise_plan(plan, [{"op": "set_trim", "id": "c2", "out_s": 1.2}, {"op": "add_audio", "audio": sfx.model_dump(mode="json")},
                               {"op": "set_text", "id": "nope", "changes": {"text": "x"}}][:2])
    assert new.status == "draft" and new.revision == plan.revision + 1
    steps = P.plan_delta_steps(plan, new)
    refs = [(s["plan_ref"], s["action"]) for s in steps]
    assert ("c2", "trim_clip") in refs and ("s1", "add_sfx") in refs and refs[-1][1] == "re_export"
    assert not any(r[0] == "c1" for r in refs), "unchanged clips produce no steps"
    assert all(s["expected_observation"] for s in steps), "every step says what must be seen before it counts"
