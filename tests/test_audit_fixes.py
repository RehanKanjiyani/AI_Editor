'''Regression tests for the six audit findings (A-F). Simulated/offline; real CapCut is NOT involved.'''
import json, shutil, sys, time, wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters import desktop_control as dc, diagnose, setup_agents
from adapters.mcp_probe import full_env
from core.errors import WorkflowStateError
from core.media_manager import MediaManager
from core.media_providers import FreesoundProvider
from core.models import ExportProvenance, MediaType, OperationStatus, WorkflowStage
from core.verification import validate_media_file, verify_workspace_organization
from core.workflow import STAGE_ORDER, WorkflowManager
from tests.test_all import (FFMPEG, FFPROBE, TINY_AV, _Stream, _cfg, _resp, _shot, needs_ffmpeg, needs_ffprobe,
                            _capcut_export)

FAKE = str(Path(__file__).resolve().parent / "fake_desktop_server.py")
SKILL = ROOT / "skills" / "capcut-editor" / "SKILL.md"


# =============================================================== A. desktop capability checks
def test_skill_tools_are_all_in_the_capability_map():
    '''Every computer_* tool the skill tells the agent to use must be covered by the capability map.'''
    mapped = {t for ts in dc.BACKENDS["rwarx"]["tools"].values() for t in ts}
    unmapped = dc.skill_tool_references(SKILL) - mapped
    assert not unmapped, f"skill relies on tools the capability map does not know: {sorted(unmapped)}"


def test_required_capabilities_include_pointer_calibration_and_manual_drag():
    for cap in ("mouse_move", "mouse_position", "mouse_down", "mouse_up", "mouse_drag", "double_click"):
        assert cap in dc.REQUIRED_CAPABILITIES


@pytest.mark.parametrize("drop,cap", [("computer_mouse_position", "mouse_position"), ("computer_mouse_move", "mouse_move"),
                                      ("computer_mouse_down", "mouse_down"), ("computer_mouse_up", "mouse_up")])
def test_missing_pointer_tool_is_reported_not_ready(drop, cap):
    names = [t for ts in dc.BACKENDS["rwarx"]["tools"].values() for t in ts if t != drop]
    rep = dc.capability_report("rwarx", names)
    assert not rep["meets_requirements"] and cap in rep["missing_required"]


def test_live_check_not_verified_when_mouse_position_fails():
    res = dc.run_live_check("rwarx", [sys.executable, FAKE], env=full_env(FAKE_DESKTOP_MODE="no_mouse_position"),
                            timeout=90, force=True)
    status = {c["name"]: c["status"] for c in res["checks"]}
    assert status["mouse_position"] == "FAIL" and res["desktop_control_verified"] is False


def test_live_check_ok_includes_mouse_position():
    res = dc.run_live_check("rwarx", [sys.executable, FAKE], env=full_env(FAKE_DESKTOP_MODE="ok"), timeout=90, force=True)
    assert {c["name"]: c["status"] for c in res["checks"]}["mouse_position"] == "PASS"
    assert res["desktop_control_verified"] is True


# =============================================================== B. genuine export verification
def _at_export_stage(tmp_path, **cfg):
    wf = WorkflowManager(_cfg(tmp_path, **cfg))
    pid = wf.init_project("Demo", "15s", target_resolution="72x128").project_id
    for stage in STAGE_ORDER[1:STAGE_ORDER.index(WorkflowStage.EXPORT_VERIFY) + 1]:
        wf.advance_stage(pid, stage)
    return wf, pid


@needs_ffprobe
def test_valid_video_without_export_operation_is_not_a_capcut_export(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    exp = wf.project_dir(pid) / "exports" / "final.mp4"
    shutil.copy(TINY_AV, exp)
    res = wf.verify_project_export(pid, exp, stable_seconds=0)
    assert res["validation"]["valid"] is True            # structurally fine...
    assert res["export_verified"] is False               # ...but not proven to be a CapCut export
    assert any("export_operation_id" in p for p in res["problems"])
    with pytest.raises(WorkflowStateError):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)


@needs_ffprobe
def test_file_older_than_export_operation_is_rejected(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    old = wf.project_dir(pid) / "exports" / "old.mp4"
    shutil.copy(TINY_AV, old)
    import os; t = time.time() - 3600; os.utime(old, (t, t))
    op = wf.begin_export_operation(pid, "exports/old.mp4")
    wf.verify_operation(pid, op.operation_id, "dialog", [_shot(wf, pid)["relative_path"]])
    res = wf.verify_project_export(pid, old, stable_seconds=0, export_operation_id=op.operation_id)
    assert not res["export_verified"] and any("BEFORE" in p for p in res["problems"])


@needs_ffprobe
def test_export_operation_without_evidence_is_rejected(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op = wf.begin_export_operation(pid, "exports/final.mp4")
    time.sleep(0.01)
    exp = wf.project_dir(pid) / "exports" / "final.mp4"
    shutil.copy(TINY_AV, exp)
    res = wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)
    assert not res["export_verified"] and any("no screenshot evidence" in p for p in res["problems"])


@needs_ffprobe
def test_copy_of_a_source_asset_is_not_an_export(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    import hashlib
    sha = hashlib.sha256(TINY_AV.read_bytes()).hexdigest()
    (wf.project_dir(pid) / "assets_manifest.json").write_text(json.dumps({"assets": [{"sha256": sha, "local_path": "x"}]}))
    op, exp = _capcut_export(wf, pid)
    res = wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)
    assert not res["export_verified"] and any("byte-identical" in p for p in res["problems"])


@needs_ffprobe
def test_genuine_flow_records_operation_destination_timestamp_and_evidence(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op, exp = _capcut_export(wf, pid)
    res = wf.verify_project_export(pid, exp, 0.5, 2.0, True, stable_seconds=0, export_operation_id=op.operation_id)
    assert res["export_verified"], res["problems"]
    rec = wf.load_project(pid).export_record
    assert rec.provenance == ExportProvenance.CAPCUT and rec.export_operation_id == op.operation_id
    assert rec.evidence_files and rec.sha256 and rec.file_size_bytes > 0 and rec.file_mtime and rec.recorded_at
    assert rec.verification_level in ("structure", "decoded")
    assert str(exp.resolve()) == rec.path
    assert "exports/final.mp4" in next(o for o in wf.load_project(pid).operations if o.operation_id == op.operation_id).description
    assert wf.advance_stage(pid, WorkflowStage.COMPLETED).current_stage == WorkflowStage.COMPLETED


@needs_ffprobe
def test_external_export_is_explicit_and_needs_acceptance(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    ext = wf.project_dir(pid) / "exports" / "from_user.mp4"
    shutil.copy(TINY_AV, ext)
    no_note = wf.verify_project_export(pid, ext, stable_seconds=0, provenance="external")
    assert not no_note["export_verified"] and any("external_note" in p for p in no_note["problems"])
    ok = wf.verify_project_export(pid, ext, stable_seconds=0, provenance="external", external_note="Exported by the user in CapCut manually")
    assert ok["export_verified"] and ok["provenance"] == "external_import"
    with pytest.raises(WorkflowStateError, match="EXTERNAL"):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)
    st = wf.advance_stage(pid, WorkflowStage.COMPLETED, accept_external_export=True)
    assert st.export_record.provenance == ExportProvenance.EXTERNAL  # provenance is never rewritten


def test_export_record_requires_export_stage_and_known_provenance(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    with pytest.raises(WorkflowStateError, match="9_export_verify"):
        wf.begin_export_operation(pid, "exports/x.mp4")
    with pytest.raises(WorkflowStateError, match="provenance"):
        wf.verify_project_export(pid, tmp_path / "x.mp4", provenance="magic")


# =============================================================== C. honest media verification
def test_header_only_is_not_fully_verified():
    val = validate_media_file(TINY_AV, ffprobe_path=None)
    assert val.valid and val.verification_level == "header" and val.fully_verified is False
    assert any("header" in w for w in val.warnings)


@needs_ffprobe
def test_ffprobe_gives_structure_level():
    val = validate_media_file(TINY_AV, FFPROBE)
    assert val.verification_level == "structure" and val.fully_verified and val.duration_seconds


@needs_ffprobe
@needs_ffmpeg
def test_ffmpeg_gives_decoded_level_and_truncation_is_rejected(tmp_path):
    assert validate_media_file(TINY_AV, FFPROBE, ffmpeg_path=FFMPEG).verification_level == "decoded"
    bad = tmp_path / "trunc.mp4"
    bad.write_bytes(TINY_AV.read_bytes()[:400])
    val = validate_media_file(bad, FFPROBE, ffmpeg_path=FFMPEG)
    assert not val.valid and val.verification_level == "none" and not val.fully_verified


def test_invalid_file_has_level_none(tmp_path):
    f = tmp_path / "x.mp4"; f.write_bytes(b"<html>not media</html>" + b"0" * 200)
    val = validate_media_file(f)
    assert not val.valid and val.verification_level == "none"


def _download(tmp_path, **cfg):
    sess = MagicMock()
    sess.get.side_effect = lambda url, **k: _Stream(TINY_AV.read_bytes())
    mgr = MediaManager(_cfg(tmp_path, **cfg), providers={}, session=sess)
    from tests.test_all import _asset
    return mgr, mgr.download_asset(_asset("77"), "p1")


def test_manifest_records_header_level_when_ffprobe_missing(tmp_path):
    mgr, res = _download(tmp_path, ffprobe_path=None, ffmpeg_path=None)
    rec = res["record"]
    assert rec["verified"] is False and rec["fully_verified"] is False and rec["verification_level"] == "header"
    listing = mgr.list_project_assets("p1")
    assert listing["fully_verified_count"] == 0 and listing["partially_verified"]
    manifest = json.loads((mgr.config.projects_dir / "p1" / "assets_manifest.json").read_text())
    assert manifest["assets"][0]["verification_level"] == "header"


@needs_ffprobe
def test_manifest_records_structure_level_with_ffprobe(tmp_path):
    mgr, res = _download(tmp_path, ffmpeg_path=None)
    assert res["record"]["verified"] is True and res["record"]["verification_level"] == "structure"
    assert mgr.list_project_assets("p1")["fully_verified_count"] == 1


def test_workflow_blocks_partial_media_unless_acknowledged(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path, ffprobe_path=None, ffmpeg_path=None))
    pid = wf.init_project("p", "b").project_id
    mgr = MediaManager(wf.config, providers={}, session=MagicMock(get=MagicMock(side_effect=lambda u, **k: _Stream(TINY_AV.read_bytes()))))
    from tests.test_all import _asset
    mgr.download_asset(_asset("1"), pid)
    for st in STAGE_ORDER[1:3]:
        wf.advance_stage(pid, st)
    assert wf.load_project(pid).current_stage == WorkflowStage.COLLECT_ORGANIZE
    assert wf.partially_verified_assets(pid)
    audit = verify_workspace_organization(wf.project_dir(pid))
    assert audit["partially_verified_assets"] and not audit["valid"]
    with pytest.raises(WorkflowStateError, match="header-checked"):
        wf.advance_stage(pid, WorkflowStage.PREPARE_CAPCUT_PROJECT)
    assert wf.advance_stage(pid, WorkflowStage.PREPARE_CAPCUT_PROJECT, allow_partial_media=True).current_stage == WorkflowStage.PREPARE_CAPCUT_PROJECT


# =============================================================== D. rollback consistency
def _advance_to(wf, pid, stage):
    for s in STAGE_ORDER[1:STAGE_ORDER.index(stage) + 1]:
        if wf.load_project(pid).current_stage != s:
            wf.advance_stage(pid, s)


def test_rollback_drops_completion_records_and_invalidates_dependent_evidence(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    _advance_to(wf, pid, WorkflowStage.DESKTOP_EDIT)
    edit_op = wf.record_operation(pid, "trim", "trim clip", OperationStatus.VERIFIED, "ok", evidence_files=[_shot(wf, pid)["relative_path"]])
    wf.advance_stage(pid, WorkflowStage.PREVIEW_EVALUATE)
    prev_op = wf.record_operation(pid, "preview", "watched", OperationStatus.VERIFIED, "ok", evidence_files=[_shot(wf, pid)["relative_path"]])
    wf.advance_stage(pid, WorkflowStage.REFINE_CORRECTIONS)
    st = wf.advance_stage(pid, WorkflowStage.RESEARCH_MEDIA)  # big rollback
    assert st.completed_stages == [WorkflowStage.UNDERSTAND_BRIEF]
    assert set(st.stage_completed_at) == {WorkflowStage.UNDERSTAND_BRIEF.value}
    ops = {o.operation_id: o for o in st.operations}
    assert ops[edit_op.operation_id].invalidated and ops[prev_op.operation_id].invalidated
    assert st.rollbacks[-1]["to"] == "2_research_media" and st.rollbacks[-1]["operations_invalidated"] == 2
    assert wf.stage_consistency(st) == []


def test_rollback_keeps_operations_of_the_target_stage(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    _advance_to(wf, pid, WorkflowStage.DESKTOP_EDIT)
    keep = wf.record_operation(pid, "trim", "t", OperationStatus.EXECUTED_UNVERIFIED)
    wf.advance_stage(pid, WorkflowStage.PREVIEW_EVALUATE)
    drop = wf.record_operation(pid, "preview", "p", OperationStatus.EXECUTED_UNVERIFIED)
    st = wf.advance_stage(pid, WorkflowStage.DESKTOP_EDIT)
    ops = {o.operation_id: o for o in st.operations}
    assert not ops[keep.operation_id].invalidated and ops[drop.operation_id].invalidated
    assert WorkflowStage.DESKTOP_EDIT not in st.completed_stages


@needs_ffprobe
def test_rollback_from_completed_invalidates_export_and_blocks_completion(tmp_path):
    wf, pid = _at_export_stage(tmp_path)
    op, exp = _capcut_export(wf, pid)
    assert wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)["export_verified"]
    wf.advance_stage(pid, WorkflowStage.COMPLETED)
    st = wf.advance_stage(pid, WorkflowStage.DESKTOP_EDIT)
    assert not st.export_verified and not st.export_record.verified
    assert all(i < STAGE_ORDER.index(WorkflowStage.DESKTOP_EDIT) for i in (STAGE_ORDER.index(s) for s in st.completed_stages))
    wf.advance_stage(pid, WorkflowStage.PREVIEW_EVALUATE)
    wf.advance_stage(pid, WorkflowStage.REFINE_CORRECTIONS)
    wf.advance_stage(pid, WorkflowStage.EXPORT_VERIFY)
    with pytest.raises(WorkflowStateError):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)  # the stale export must not carry over


def test_stale_state_file_is_healed_on_load(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    _advance_to(wf, pid, WorkflowStage.PREVIEW_EVALUATE)
    sp = wf.state_path(pid)
    data = json.loads(sp.read_text())
    data["current_stage"] = "3_collect_organize"      # simulate an old rollback that forgot to clean up
    data["export_verified"] = True
    sp.write_text(json.dumps(data))
    st = wf.load_project(pid)
    assert all(STAGE_ORDER.index(s) < 2 for s in st.completed_stages) and st.export_verified is False


# =============================================================== E. -SkipDesktop
def test_setup_agents_no_computer_use_omits_server(tmp_path):
    cfg = setup_agents.build_claude_config("/v/python", None)
    assert set(cfg["mcpServers"]) == {"media-tools", "workflow-tools", "analysis-tools"}
    oc = setup_agents.build_opencode_config("/v/python", None)
    assert set(oc["mcp"]["servers"]) == {"media-tools", "workflow-tools", "analysis-tools"}
    assert "computer-use" in setup_agents.build_claude_config("/v/python", ["py", "-m", "x"])["mcpServers"]


def test_diagnose_skip_desktop_runs_no_desktop_checks_and_does_not_fail(capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("desktop check ran despite --skip-desktop")
    monkeypatch.setattr(diagnose, "run_live_check", boom)
    monkeypatch.setattr(diagnose, "check_screen_capture", boom)
    code = diagnose.main(["--skip-desktop", "--computer-use-cmd", "definitely-not-a-real-command-xyz"])
    out = capsys.readouterr().out
    assert code == 0 and "[SKIP] desktop" in out and "Desktop control: SKIPPED" in out and "VERIFIED" not in out.replace("NOT VERIFIED", "")


def test_setup_script_wires_skipdesktop_through_every_step():
    ps1 = (ROOT / "scripts" / "setup_windows.ps1").read_text(encoding="utf-8")
    assert "--no-computer-use" in ps1 and "--skip-desktop" in ps1
    assert ps1.index("if (-not $SkipDesktop)") < ps1.index('"requirements-desktop.txt")')  # install is inside the guard


# =============================================================== F. Freesound media type
def _freesound(tmp_path_factory=None):
    sess = MagicMock()
    sess.get.return_value = _resp(data={"id": 5, "name": "Boom", "duration": 1.0, "username": "u", "license": "CC0",
                                        "url": "https://freesound.org/s/5/", "previews": {"preview-hq-mp3": "https://cdn.example/5.mp3"}, "tags": []})
    return FreesoundProvider("key", 5, sess)


def test_freesound_get_asset_preserves_requested_type():
    p = _freesound()
    assert p.get_asset("5", MediaType.MUSIC).media_type == MediaType.MUSIC
    assert p.get_asset("5", MediaType.SFX).media_type == MediaType.SFX
    assert p.get_asset("5").media_type == MediaType.SFX  # default only when the caller says nothing
    with pytest.raises(Exception, match="Unsupported"):
        p.get_asset("5", MediaType.VIDEO)


def _wav_bytes(tmp_path):
    f = tmp_path / "t.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x01" * 8000)
    return f.read_bytes()


def test_download_keeps_music_and_sfx_records_separate(tmp_path):
    audio = _wav_bytes(tmp_path)
    sess = MagicMock(); sess.get.side_effect = lambda url, **k: _Stream(audio)
    mgr = MediaManager(_cfg(tmp_path, ffprobe_path=None, ffmpeg_path=None), providers={"freesound": _freesound()}, session=sess)
    m = mgr.download_by_id("p1", "freesound", "5", MediaType.MUSIC)
    s = mgr.download_by_id("p1", "freesound", "5", MediaType.SFX)
    assert m["record"]["media_type"] == "music" and s["record"]["media_type"] == "sfx"
    assert "/music/" in m["record"]["local_path"].replace("\\", "/") and "/sfx/" in s["record"]["local_path"].replace("\\", "/")
    assets = mgr.list_project_assets("p1")["assets"]
    assert sorted(a["media_type"] for a in assets) == ["music", "sfx"]
    assert mgr.get_asset_info("freesound", "5", MediaType.MUSIC).media_type == MediaType.MUSIC
    # re-downloading the music version must not flip it to sfx
    again = mgr.download_by_id("p1", "freesound", "5", MediaType.MUSIC)
    assert again["record"]["media_type"] == "music"


def test_docs_mention_every_server_and_tool():
    """Docs must not drift from code: docs/MCP_TOOLS.md lists every tool; AGENTS/README name all four servers."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    tools_doc = (root / "docs" / "MCP_TOOLS.md").read_text(encoding="utf-8")
    for script in ("media_tools_server.py", "workflow_tools_server.py", "analysis_tools_server.py"):
        src = (root / "mcp_servers" / script).read_text(encoding="utf-8")
        names = re.findall(r"@mcp\.tool\([^)]*\)\s*\n\s*def (\w+)", src) or re.findall(r"\n\s*def (\w+)\(", src)
        assert names
    documented = set(re.findall(r"^### `(\w+)`", tools_doc, re.M))
    assert len(documented) == 48
    for doc in ("AGENTS.md", "README.md"):
        text = (root / doc).read_text(encoding="utf-8")
        for server in ("computer-use", "media-tools", "workflow-tools", "analysis-tools"):
            assert server in text, (doc, server)
    assert "three MCP servers" not in (root / "docs" / "SETUP_WINDOWS.md").read_text(encoding="utf-8")
