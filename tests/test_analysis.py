'''Tests for reference analysis, footage indexing, selection, planning, audio selection and critique.

Pure-logic tests use synthetic frames/samples (no FFmpeg). Media tests generate small genuine videos with FFmpeg
(tests/media_factory.py) and are SKIPPED with a reason when ffmpeg/ffprobe are missing. Nothing here touches CapCut.
'''
import array, json, math, shutil, sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import audio_selection as AS, planner as P, selection as SEL
from core.analysis import audio as A, signals as S, text as T, transcript as TR
from core.analysis.footage import FootageIndex
from core.analysis.reference import analyze_reference
from core.critique import apply_corrections, critique_export
from tests.test_all import FFMPEG, FFPROBE, needs_ffmpeg, needs_ffprobe

needs_ff = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not installed: cannot generate or analyse test media")
N = S.FRAME_W * S.FRAME_H


def flat(v: int) -> bytes:
    return bytes([v]) * N


def noise(seed: int, lo=20, hi=230) -> bytes:
    x = seed * 2654435761 % 2 ** 32
    out = bytearray()
    for _ in range(N):
        x = (1103515245 * x + 12345) % 2 ** 31
        out.append(lo + (x >> 8) % (hi - lo))
    return bytes(out)


# =================================================================== signals (synthetic frames)
def test_hard_cut_boundary_and_shots():
    a, b = noise(1), noise(2)
    frames = [a] * 12 + [b] * 12
    r = S.analyze_frames(frames, 12)
    assert [x["type"] for x in r["boundaries"]] == ["cut"] and abs(r["boundaries"][0]["time"] - 1.0) < 0.1
    assert [round(s["duration"], 1) for s in r["shots"]] == [1.0, 1.0]


def test_dissolve_is_classified_as_dissolve():
    a, b = noise(3), noise(4)
    mix = [bytes(int(x * (1 - t) + y * t) for x, y in zip(a, b)) for t in [i / 8 for i in range(1, 8)]]
    r = S.analyze_frames([a] * 12 + mix + [b] * 12, 12)
    assert [x["type"] for x in r["boundaries"]] == ["dissolve"]


def test_black_and_freeze_segments_and_letterbox():
    r = S.analyze_frames([noise(5)] * 6 + [flat(2)] * 6 + [noise(6)] * 12, 12)
    assert r["black_segments"] and abs(r["black_segments"][0]["start"] - 0.5) < 0.1
    assert r["freeze_segments"], "a held non-black frame is reported as a freeze"
    lb = bytearray(noise(7))
    for r_ in list(range(0, 4)) + list(range(S.FRAME_H - 4, S.FRAME_H)):
        lb[r_ * S.FRAME_W:(r_ + 1) * S.FRAME_W] = bytes(S.FRAME_W)
    frames = []
    for i in range(10):
        f = bytearray(noise(10 + i))
        f[:4 * S.FRAME_W] = bytes(4 * S.FRAME_W)
        f[(S.FRAME_H - 4) * S.FRAME_W:] = bytes(4 * S.FRAME_W)
        frames.append(bytes(f))
    assert S.analyze_frames(frames, 10)["letterboxed"] is True


def test_too_few_frames_is_handled():
    assert S.analyze_frames([], 10)["shots"] == [] and S.analyze_frames([noise(1)], 10)["frame_count"] == 1


def test_aspect_label_and_missing_ffprobe(tmp_path):
    assert S.aspect_label(1080, 1920) == "9:16" and S.aspect_label(1920, 1080) == "16:9" and S.aspect_label(None, 5) is None
    f = tmp_path / "x.mp4"; f.write_bytes(b"0" * 200)
    with pytest.raises(S.AnalysisError, match="ffprobe is required"):
        S.probe(f, None)
    with pytest.raises(S.AnalysisError, match="not found"):
        S.probe(tmp_path / "nope.mp4", "ffprobe")


# =================================================================== audio (synthetic samples)
def _samples(seconds, fn):
    return array.array("h", [int(fn(i / A.RATE)) for i in range(int(seconds * A.RATE))])


def test_audio_silence_clipping_and_tempo():
    sil = A.analyze_samples(_samples(2, lambda t: 0))
    assert sil["silence_ratio"] == 1.0 and sil["bpm"] is None
    clip = A.analyze_samples(_samples(1, lambda t: 32767 if math.sin(2 * math.pi * 200 * t) > 0 else -32768))
    assert clip["clipped_sample_ratio"] > 0.9 and clip["peak_db"] > -0.1
    def clicks(t):  # 120 BPM click track: a short burst every 0.5 s
        return 20000 * math.sin(2 * math.pi * 1000 * t) if (t % 0.5) < 0.02 else 0
    tempo = A.analyze_samples(_samples(8, clicks))
    assert tempo["bpm"] and any(abs(tempo["bpm"] * m - 120) < 6 for m in (0.5, 1, 2)) and len(tempo["onsets"]) >= 12
    steady = A.analyze_samples(_samples(6, lambda t: 8000 * math.sin(2 * math.pi * 440 * t)))
    assert steady["bpm"] is None, "a steady tone has no rhythm"


def test_analyze_audio_without_audio_track_short_circuits():
    assert A.analyze_audio("whatever.mp4", "ffmpeg", has_audio=False) == {"has_audio": False}


# =================================================================== transcript + text
def test_srt_parsing_and_validation():
    srt = "1\n00:00:01,000 --> 00:00:02,500\nHello there\n\n2\n00:00:03,000 --> 00:00:04,000\nSecond line\nmore\n"
    segs = TR.parse_srt(srt)
    assert segs[0] == {"start": 1.0, "end": 2.5, "text": "Hello there"} and segs[1]["text"] == "Second line more"
    assert TR.normalise_segments([{"start": 0, "end": 1, "text": " a "}])[0]["text"] == "a"
    with pytest.raises(ValueError):
        TR.normalise_segments([{"start": 2, "end": 1, "text": "x"}])
    res = TR.transcribe("x.mp4")
    assert res["available"] is False and "import_transcript" in res["reason"] or res["available"] is True


def test_text_tokens_and_coverage():
    assert T.tokens("The dogs are running!") == ["dog", "runn"]
    cov, hit = T.coverage(T.tokens("dog running"), "a dog running across the field")
    assert cov == 1.0 and hit == ["dog", "runn"]


# =================================================================== media-backed fixtures
@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not (FFMPEG and FFPROBE):
        pytest.skip("ffmpeg/ffprobe not installed")
    from tests.media_factory import make_video, render_segments
    d = tmp_path_factory.mktemp("media")
    m = {"dir": d, "make": make_video, "render": render_segments}
    m["ref"] = make_video(d / "ref.mp4", [("testsrc2", 1.0), ("rgbtestsrc", 0.8), ("testsrc", 1.2), ("testsrc2", 0.6), ("rgbtestsrc", 1.4)], xfade_after={2: 0.3})
    m["silent"] = make_video(d / "silent.mp4", [("testsrc2", 1.5), ("testsrc", 1.5)], audio=None)
    return m


def _proj(tmp_path):
    pdir = tmp_path / "proj"
    (pdir / "assets" / "footage").mkdir(parents=True)
    return pdir


@needs_ff
def test_reference_profile_is_structured_and_accurate(media, tmp_path):
    prof = analyze_reference(media["ref"], FFMPEG, FFPROBE, frames_dir=tmp_path / "fr")
    assert prof["schema_version"] == 1 and prof["source"]["sha256"] and prof["video"]["width"] == 160
    assert prof["pacing"]["shot_count"] == 5 and abs(prof["pacing"]["average_shot_length"] - 0.95) < 0.15
    assert prof["transitions"]["counts"]["dissolve"] == 1 and prof["transitions"]["counts"]["cut"] == 3
    t = prof["editing_targets"]
    assert t["aspect_ratio"] == "9:16" and t["cuts_per_minute"] > 30 and t["transition_mix"]["dissolve"] == 0.25
    assert prof["composition"]["orientation"] == "vertical" and prof["moments"][0]["kind"] == "hook"
    assert prof["text_graphics"]["available"] in (True, False)
    if not prof["text_graphics"]["available"]:
        assert "NOT analysed" in prof["text_graphics"]["reason"]
    assert (tmp_path / "fr").is_dir() and any((tmp_path / "fr").glob("shot_*.jpg"))
    json.dumps(prof)  # must be serialisable


@needs_ff
def test_reference_without_audio_and_without_video(media, tmp_path):
    prof = analyze_reference(media["silent"], FFMPEG, FFPROBE)
    assert prof["audio"]["has_audio"] is False and prof["editing_targets"]["music_bpm"] is None
    from tests.media_factory import make_video
    wav = tmp_path / "a.wav"
    import subprocess
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", str(wav)], check=True)
    with pytest.raises(S.AnalysisError, match="no video stream"):
        analyze_reference(wav, FFMPEG, FFPROBE)


@needs_ff
def test_footage_index_flags_duplicates_links_and_is_idempotent(media, tmp_path):
    pdir = _proj(tmp_path)
    a = media["make"](pdir / "assets/footage/a.mp4", [("testsrc2", 1.5), ("black", 0.8), ("rgbtestsrc", 1.2)])
    b = media["make"](pdir / "assets/footage/b.mp4", [("testsrc2", 1.5), ("testsrc", 1.0)], audio=None)
    import hashlib
    (pdir / "assets_manifest.json").write_text(json.dumps({"assets": [{"sha256": hashlib.sha256(a.read_bytes()).hexdigest(), "canonical_key": "pexels:9", "provider": "pexels",
                                                                           "provider_id": "9", "title": "Pretty beach", "license": "Pexels", "author": "x", "source_url": "u", "media_type": "video",
                                                                           "local_path": str(a)}]}))
    fi = FootageIndex(pdir, FFMPEG, FFPROBE)
    ra, rb = fi.index_clip(a), fi.index_clip(b)
    assert ra["manifest"]["provider"] == "pexels" and rb["manifest"] is None, "provider metadata stays linked to the file"
    assert ra["project_relative_path"] == "assets/footage/a.mp4" and ra["probe"]["has_audio"] and rb["audio"] == {"has_audio": False}
    black = next(s for s in ra["shots"] if "black" in s["flags"])
    assert black["usable"] is False and any(s["usable"] for s in ra["shots"]) and ra["usable"]
    dups = fi.load()["duplicates"]
    assert any({ra["clip_id"] + ":0", rb["clip_id"] + ":0"} == {g["primary"], *g["duplicates"]} for g in dups)
    again = fi.index_clip(a)
    assert again["already_indexed"] and len(fi.load()["clips"]) == 2
    assert all((pdir / s["thumbnail"]).is_file() for s in ra["shots"] if s.get("thumbnail"))
    assert fi.contact_sheet(ra["clip_id"]).is_file()


@needs_ff
def test_unknown_duration_and_missing_tools(media, tmp_path, monkeypatch):
    pdir = _proj(tmp_path)
    a = media["make"](pdir / "assets/footage/a.mp4", [("testsrc2", 2.0)], audio=None)
    real = S.probe
    monkeypatch.setattr("core.analysis.footage.S.probe", lambda p, f: {**real(p, f), "duration_seconds": None, "duration_known": False})
    rec = FootageIndex(pdir, FFMPEG, FFPROBE).index_clip(a)
    assert "duration_unknown_in_container" in rec["flags"] and rec["duration_seconds"] and abs(rec["duration_seconds"] - 2.0) < 0.3
    with pytest.raises(S.AnalysisError, match="required"):
        FootageIndex(pdir, None, None).index_clip(a)
    junk = pdir / "assets/footage/junk.mp4"; junk.write_bytes(b"not a video" * 50)
    with pytest.raises(S.AnalysisError):
        FootageIndex(pdir, FFMPEG, FFPROBE).index_clip(junk)


@needs_ff
def test_annotations_search_and_filenames_are_not_evidence(media, tmp_path):
    pdir = _proj(tmp_path)
    beach = media["make"](pdir / "assets/footage/beach_dog_running.mp4", [("testsrc2", 2.0)], audio=None)
    other = media["make"](pdir / "assets/footage/clip2.mp4", [("testsrc", 2.0)], audio=None)
    fi = FootageIndex(pdir, FFMPEG, FFPROBE)
    r1, r2 = fi.index_clip(beach), fi.index_clip(other)
    assert fi.search("dog running") == [], "a matching file name is not evidence"
    fi.annotate(r2["clip_id"], 0, 2, "a dog running along the shore", tags=["dog"], framing="good")
    hits = fi.search("dog running")
    assert len(hits) == 1 and hits[0]["clip_id"] == r2["clip_id"] and hits[0]["source_path"] == str(other.resolve()) and hits[0]["from"] == "annotation"
    for bad in ({"start": 2, "end": 1}, {"start": 0, "end": 99}, {"start": 0, "end": 1, "description": " "}, {"start": 0, "end": 1, "framing": "great"}):
        kw = {"start": 0, "end": 1, "description": "x", **bad}
        with pytest.raises(ValueError):
            fi.annotate(r2["clip_id"], **kw)
    with pytest.raises(KeyError):
        fi.annotate("nope", 0, 1, "x")
    fi.set_transcript(r1["clip_id"], [{"start": 0, "end": 1, "text": "look at that wave"}], "imported")
    assert fi.search("wave")[0]["from"] == "transcript"


@needs_ff
def test_selection_is_explainable_and_not_name_driven(media, tmp_path):
    pdir = _proj(tmp_path)
    dog_named = media["make"](pdir / "assets/footage/dog.mp4", [("testsrc2", 2.5)], audio=None)
    real_dog = media["make"](pdir / "assets/footage/c2.mp4", [("testsrc", 2.5), ("black", 0.7)], audio=None)
    fi = FootageIndex(pdir, FFMPEG, FFPROBE)
    a, b = fi.index_clip(dog_named), fi.index_clip(real_dog)
    res = SEL.select_clips(fi.load(), "dog", target_duration=2.0)
    assert res["sequence"] == [] and any("needs_annotation" in w or "annotation" in w for w in res["warnings"])
    fi.annotate(b["clip_id"], 0, 2.5, "a dog running", tags=["dog"], framing="good")
    res = SEL.select_clips(fi.load(), "dog", target_duration=2.0)
    assert [Path(s["source_path"]).name for s in res["sequence"]] == ["c2.mp4"]
    s0 = res["sequence"][0]
    assert s0["reasons"] and set(s0["components"]) >= {"relevance", "quality", "composition", "duration_fit", "continuity"} and s0["in_point"] < s0["out_point"]
    assert any("flags" in k["reason"] for k in res["skipped"]), "the black shot is excluded with a reason"
    assert res["total_duration"] <= 2.0 + 1e-6
    short = SEL.select_clips(fi.load(), "dog", target_duration=10.0)
    assert any("Shortfall" in w for w in short["warnings"])
    avoided = SEL.select_clips(fi.load(), "dog", target_duration=2.0, avoid_clip_ids=[b["clip_id"]])
    assert avoided["sequence"] == []


@needs_ff
def test_selection_uses_reference_and_limits_repetition_and_duplicates(media, tmp_path):
    pdir = _proj(tmp_path)
    x = media["make"](pdir / "assets/footage/x.mp4", [("testsrc2", 1.4), ("rgbtestsrc", 1.4), ("testsrc", 1.4)], audio=None)
    y = media["make"](pdir / "assets/footage/y.mp4", [("testsrc2", 1.4)], audio=None)  # same picture as x's first shot
    fi = FootageIndex(pdir, FFMPEG, FFPROBE)
    rx, ry = fi.index_clip(x), fi.index_clip(y)
    for r in (rx, ry):
        fi.annotate(r["clip_id"], 0, 1.4, "city street", framing="ok")
    ref = analyze_reference(__import__("tests.media_factory", fromlist=["x"]).make_video(tmp_path / "ref.mp4", [("testsrc2", 1.0), ("testsrc", 1.0), ("rgbtestsrc", 1.0)]), FFMPEG, FFPROBE)
    res = SEL.select_clips(fi.load(), "city street", target_duration=8.0, reference=ref, max_uses_per_clip=1)
    keys = [s["candidate_id"] for s in res["sequence"]]
    assert len(keys) == len(set(keys)) and len({s["clip_id"] for s in res["sequence"]} & {rx["clip_id"], ry["clip_id"]}) >= 1
    assert all(sum(1 for s in res["sequence"] if s["clip_id"] == c) <= 1 for c in (rx["clip_id"], ry["clip_id"]))
    assert res["request"]["used_reference"] and all(s["components"]["reference_similarity"] is not None for s in res["sequence"])
    dup_losers = {d for g in fi.load()["duplicates"] for d in g["duplicates"]}
    assert not dup_losers & set(keys)


# =================================================================== planner
def _plan(tmp_path, clips=2):
    src = tmp_path / "s.mp4"; src.write_bytes(b"0" * 300)
    plan = P.EditPlan(project_id="p", target=P.Target(duration_seconds=3.0, resolution="1080x1920"))
    for i in range(clips):
        plan.clips.append(P.PlanClip(id=f"c{i + 1}", source_path=str(src), in_s=0.5, out_s=2.0))
    P.ripple(plan)
    return plan, src


def test_plan_validation_catches_real_problems(tmp_path):
    plan, src = _plan(tmp_path)
    assert P.validate_plan(plan)["valid"]
    bad = plan.model_copy(deep=True)
    bad.clips[0].out_s = 0.1
    bad.clips[1].timeline_start = 9.0
    bad.clips[1].source_path = str(tmp_path / "missing.mp4")
    bad.text.append(P.PlanText(id="t1", text="hi", start=20.0, end=30.0))
    bad.audio.append(P.PlanAudio(id="d1", role="dialogue", source=P.AudioSource(kind="asset", path=str(src))))
    errs = " | ".join(P.validate_plan(bad)["errors"])
    for needle in ("out_s", "gap/overlap", "source file not found", "outside the video", "stock provider"):
        assert needle in errs, needle
    idx = {"clips": {"k": {"duration_seconds": 1.0, "usable": False, "unusable_reasons": ["blurry"], "shots": []}}}
    p2 = plan.model_copy(deep=True); p2.clips[0].clip_id = "k"
    e2 = " | ".join(P.validate_plan(p2, idx)["errors"])
    assert "beyond the source duration" in e2 and "unusable" in e2


def test_plan_audio_role_must_match_asset_type_and_conflicts_warn(tmp_path):
    plan, src = _plan(tmp_path)
    music = tmp_path / "m.mp3"; music.write_bytes(b"0" * 300)
    manifest = {"assets": [{"local_path": str(music), "canonical_key": "freesound:5:sfx", "media_type": "sfx", "license": "CC0"}]}
    plan.audio.append(P.PlanAudio(id="m1", role="music", source=P.AudioSource(kind="asset", path=str(music)), out_s=3.0, volume_db=-10))
    v = P.validate_plan(plan, None, manifest)
    assert any("downloaded as 'sfx'" in e for e in v["errors"])
    plan.audio[0].source = P.AudioSource(kind="file", path=str(music))
    plan.clips[0].mute_source_audio = False
    plan.audio.append(P.PlanAudio(id="d1", role="dialogue", source=P.AudioSource(kind="clip_audio", clip_id="zzz"), out_s=2.0))
    v = P.validate_plan(plan, None, manifest)
    assert any("no plan clip from it keeps its source audio" in e for e in v["errors"])
    plan.clips[0].clip_id = "zzz"
    plan.audio[0].timeline_start = 0.0
    v = P.validate_plan(plan, None, manifest)
    assert any("without ducking" in w for w in v["warnings"]) and not any("source audio" in e for e in v["errors"])


def test_revise_is_atomic_versioned_and_resets_approval(tmp_path):
    plan, _ = _plan(tmp_path)
    plan.status = "approved"
    new = P.revise_plan(plan, [{"op": "set_trim", "id": "c1", "out_s": 1.5}, {"op": "move_clip", "id": "c2", "position": 0}])
    assert new.revision == 2 and new.status == "draft" and [c.id for c in new.clips] == ["c2", "c1"]
    assert new.clips[1].timeline_start == pytest.approx(new.clips[0].duration) and len(new.history) == 1
    assert plan.revision == 1 and [c.id for c in plan.clips] == ["c1", "c2"], "the original is untouched"
    with pytest.raises(P.PlanError):
        P.revise_plan(plan, [{"op": "set_trim", "id": "c1", "out_s": 1.0}, {"op": "set_trim", "id": "nope", "out_s": 1.0}])
    with pytest.raises(P.PlanError, match="unknown operation"):
        P.revise_plan(plan, [{"op": "explode"}])
    with pytest.raises(P.PlanError):
        P.revise_plan(plan, [{"op": "set_audio", "id": "x", "changes": {}}])
    assert plan.clips[0].out_s == 2.0


def test_approve_requires_valid_plan_and_steps_are_observable(tmp_path):
    plan, src = _plan(tmp_path)
    plan.clips[0].transition_in = P.Transition(type="dissolve", duration=0.3)
    plan.text.append(P.PlanText(id="t1", text="Hello", start=0.5, end=2.0))
    with pytest.raises(P.PlanError, match="validation errors"):
        P.approve_plan(plan, {"valid": False, "errors": ["x"]})
    P.approve_plan(plan, P.validate_plan(plan))
    assert plan.status == "approved"
    steps = P.capcut_steps(plan)
    assert [s["phase"] for s in steps][0] == "import" and steps[-1]["action"] == "export"
    assert all(s["expected_observation"] and s["record_as"] for s in steps)
    assert {"place_clip", "trim_clip", "add_transition", "add_text"} <= {s["action"] for s in steps}
    new = P.revise_plan(plan, [{"op": "set_trim", "id": "c2", "out_s": 1.2}])
    delta = P.plan_delta_steps(plan, new)
    assert any(s["plan_ref"] == "c2" for s in delta) and not any(s["plan_ref"] == "c1" and s["action"] == "trim_clip" for s in delta) and delta[-1]["action"] == "re_export"


def test_plan_persistence_and_history(tmp_path):
    plan, _ = _plan(tmp_path)
    P.save_plan(tmp_path, plan, "created")
    assert P.load_plan(tmp_path).history[0]["change"] == "created" and (tmp_path / "analysis/plan_history/plan_r001.json").is_file()
    (tmp_path / "analysis/edit_plan.json").write_text("{not json")
    with pytest.raises(P.PlanError):
        P.load_plan(tmp_path)
    with pytest.raises(P.PlanError, match="empty plan"):
        P.build_plan("p", "b", {"sequence": []})


def test_beat_snapping_moves_cuts_within_limits(tmp_path):
    plan, _ = _plan(tmp_path, clips=3)
    moved = P.snap_cuts_to_beats(plan, [1.6, 3.1], None, max_shift=0.2)
    assert moved >= 1 and abs(plan.clips[0].timeline_end - 1.6) < 0.02
    assert P.snap_cuts_to_beats(plan, [10.0], None) == 0


# =================================================================== audio selection
def _asset(**kw):
    return {"provider": "jamendo", "provider_id": "1", "title": "Calm piano", "author": "A", "license": "https://creativecommons.org/licenses/by-nc/3.0/", "source_url": "u",
            "duration_seconds": 40.0, "tags": [], **kw}


def test_music_scoring_duration_tempo_vocals_and_licence(tmp_path):
    plan, _ = _plan(tmp_path, clips=2)
    ref = {"editing_targets": {"music_bpm": 120.0}, "style_summary": {"tags": ["fast_paced"]}}
    good = AS.evaluate_music(_asset(duration_seconds=6.0), {"bpm": 119.0, "onsets": [1.5, 3.0], "approx_rms_db": -20, "clipped_sample_ratio": 0}, plan, ref, ["energetic"])
    short = AS.evaluate_music(_asset(duration_seconds=1.0), None, plan, ref)
    assert good["components"]["duration"] == 1.0 and short["components"]["duration"] < 0.5 and any("looped" in w for w in short["warnings"])
    assert good["components"]["tempo"] > 0.9 and good["components"]["cut_sync"] == 1.0 and good["suggested_in_seconds"] == 0.0
    assert "non_commercial" in good["licence_flags"] and "attribution_required" in good["licence_flags"] and "A" in good["attribution"]
    plan.clips[0].mute_source_audio = False
    vocal = AS.evaluate_music(_asset(tags=["vocals"]), {"bpm": 120, "approx_rms_db": -10}, plan, ref)
    assert vocal["components"]["dialogue_safety"] <= 0.5 and any("compete" in w for w in vocal["warnings"]) and vocal["score"] < good["score"]


def test_music_queries_use_style_and_sfx_skip_speech(tmp_path):
    plan, _ = _plan(tmp_path, clips=3)
    q = AS.music_queries("a summer city trip", {"style_summary": {"tags": ["fast_paced", "colourful"]}}, plan)
    assert q["queries"] and all("instrumental" in x for x in q["queries"]) and "energetic" in q["moods"] and q["min_duration"] == plan.total_duration
    plan.clips[1].transition_in = P.Transition(type="dissolve", duration=0.4)
    plan.clips[2].mute_source_audio = False  # speech from 3.0s on
    slots = AS.sfx_slots(plan)
    assert any(s["kind"] == "whoosh" for s in slots) and all(not (plan.clips[2].timeline_start <= s["time"] <= plan.clips[2].timeline_end) for s in slots)
    item = AS.music_plan_item(plan, {"local_path": "m.mp3", "canonical_key": "jamendo:1:music", "duration_seconds": 100}, {"suggested_in_seconds": 2.0, "reasons": ["r"], "attribution": "x"})
    assert item.role == "music" and item.volume_db == -22.0 and item.in_s == 2.0 and item.out_s == pytest.approx(2.0 + plan.total_duration)


# =================================================================== critique
@pytest.fixture(scope="module")
def critique_env(media, tmp_path_factory):
    d = tmp_path_factory.mktemp("crit")
    pdir = d / "proj"; (pdir / "assets/footage").mkdir(parents=True)
    A_ = media["make"](pdir / "assets/footage/a.mp4", [("testsrc2", 4.0)], audio=None)
    B_ = media["make"](pdir / "assets/footage/b.mp4", [("rgbtestsrc", 1.0), ("testsrc", 3.0)], audio=None)
    fi = FootageIndex(pdir, FFMPEG, FFPROBE)
    fi.index_clip(A_); fi.index_clip(B_)
    plan = P.EditPlan(project_id="p", target=P.Target(duration_seconds=3.5, resolution="160x284", aspect_ratio="9:16", fps=25))
    plan.clips = [P.PlanClip(id="c1", source_path=str(A_), in_s=0.5, out_s=2.0), P.PlanClip(id="c2", source_path=str(B_), in_s=2.0, out_s=4.0)]
    P.ripple(plan)
    return {"pdir": pdir, "A": A_, "B": B_, "plan": plan, "index": fi.load(), "render": media["render"], "dir": d}


@needs_ff
def test_critique_passes_a_faithful_render_and_reports_unverified(critique_env):
    e = critique_env
    good = e["render"](e["dir"] / "good.mp4", [(e["A"], 0.5, 2.0), (e["B"], 2.0, 4.0)], audio=None)
    r = critique_export(e["pdir"], e["plan"], good, FFMPEG, FFPROBE, footage_index=e["index"])
    assert r["passed"] and r["blocking_issue_count"] == 0 and Path(r["saved_to"]).is_file()
    assert {c["check"] for c in r["checks"]} >= {"duration", "resolution", "aspect_ratio", "black_frames", "content:c1", "content:c2", "cut:c2"}
    assert "does not prove" in r["summary"]


@needs_ff
def test_critique_catches_black_gap_wrong_content_and_duration(critique_env):
    e = critique_env
    bad = e["render"](e["dir"] / "bad.mp4", [(e["A"], 0.5, 2.0), ("black", 0.6), (e["A"], 0.0, 0.9), (e["B"], 2.0, 3.0)], audio=None)
    r = critique_export(e["pdir"], e["plan"], bad, FFMPEG, FFPROBE, footage_index=e["index"])
    ids = {i["id"] for i in r["issues"]}
    assert not r["passed"] and "black_frames" in ids and "content_mismatch_c2" in ids
    black = next(i for i in r["issues"] if i["id"] == "black_frames")
    assert black["severity"] == "blocking" and black["evidence"]["segments"] and black["correction"]["capcut_hint"]
    long_ = e["render"](e["dir"] / "long.mp4", [(e["A"], 0.5, 2.0), (e["B"], 2.0, 4.0), (e["B"], 0.0, 1.0)], audio=None)
    r2 = critique_export(e["pdir"], e["plan"], long_, FFMPEG, FFPROBE, footage_index=e["index"])
    dur = next(i for i in r2["issues"] if i["id"] == "duration_mismatch")
    assert dur["correction"]["auto_applicable"] and dur["correction"]["plan_operations"][0]["op"] == "set_trim"
    new, manual = apply_corrections(e["plan"], r2)
    assert new.revision == 2 and new.clips[-1].out_s == pytest.approx(3.0, abs=0.06) and new.total_duration == pytest.approx(2.5, abs=0.06)


@needs_ff
def test_critique_flags_resolution_and_audio_problems(critique_env):
    e = critique_env
    plan = e["plan"].model_copy(deep=True)
    music = e["dir"] / "m.wav"
    import subprocess
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=4", str(music)], check=True)
    plan.audio.append(P.PlanAudio(id="m1", role="music", source=P.AudioSource(kind="file", path=str(music)), out_s=3.5, volume_db=-6))
    silent = e["render"](e["dir"] / "silent.mp4", [(e["A"], 0.5, 2.0), (e["B"], 2.0, 4.0)], size="120x214", audio=None)
    r = critique_export(e["pdir"], plan, silent, FFMPEG, FFPROBE)
    ids = {i["id"] for i in r["issues"]}
    assert {"resolution_mismatch", "audio_missing"} <= ids and not r["passed"]
    loud = e["render"](e["dir"] / "loud.mp4", [(e["A"], 0.5, 2.0), (e["B"], 2.0, 4.0)], audio="loud")
    r2 = critique_export(e["pdir"], plan, loud, FFMPEG, FFPROBE)
    clip = next(i for i in r2["issues"] if i["id"] == "audio_clipping")
    assert clip["severity"] == "blocking" and clip["correction"]["plan_operations"][0] == {"op": "set_audio", "id": "m1", "changes": {"volume_db": -10.0}}
    assert any(c["check"] == "audio_balance" and c["status"] == "unverified" for c in r2["checks"])


def test_critique_missing_export_is_a_clear_error(tmp_path):
    plan, _ = _plan(tmp_path)
    with pytest.raises(S.AnalysisError, match="not found"):
        critique_export(tmp_path, plan, tmp_path / "nope.mp4", "ffmpeg", "ffprobe")
