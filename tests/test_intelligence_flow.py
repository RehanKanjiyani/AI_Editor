'''Workflow gates for the editing intelligence, plus a full pass through the real MCP tool functions
(index -> annotate -> select -> plan -> approve -> CapCut steps -> export provenance -> critique -> complete).

The CapCut export itself is SIMULATED by an FFmpeg render of the plan (tests/media_factory.render_segments); the desktop is
never touched. This verifies our orchestration and gates, not CapCut automation.
'''
import shutil, sys, time
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import planner as P
from core.errors import WorkflowStateError
from core.models import WorkflowStage
from core.workflow import STAGE_ORDER, WorkflowManager
from tests.test_all import FFMPEG, FFPROBE, TINY_AV, _cfg, _shot, needs_ffprobe

needs_ff = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not installed")


def _advance(wf, pid, upto, **flags):
    for s in STAGE_ORDER[1:STAGE_ORDER.index(upto) + 1]:
        if wf.load_project(pid).current_stage != s:
            wf.advance_stage(pid, s, **(flags if s == STAGE_ORDER[STAGE_ORDER.index(upto)] or True else {}))


def _simple_plan(wf, pid, approve=True, revision=1):
    pdir = wf.project_dir(pid)
    src = pdir / "assets/footage/s.mp4"
    shutil.copy(TINY_AV, src)
    plan = P.EditPlan(project_id=pid, revision=revision, target=P.Target(resolution="72x128"))
    plan.clips = [P.PlanClip(id="c1", source_path=str(src), in_s=0.0, out_s=0.9)]
    P.ripple(plan)
    if approve:
        P.approve_plan(plan, P.validate_plan(plan))
    P.save_plan(pdir, plan, "test")
    return plan


# ----------------------------------------------------------------------------- plan gate
def test_plan_gate_blocks_capcut_work_until_plan_is_approved(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b", require_edit_plan=True).project_id
    wf.advance_stage(pid, WorkflowStage.RESEARCH_MEDIA)
    wf.advance_stage(pid, WorkflowStage.COLLECT_ORGANIZE)
    with pytest.raises(WorkflowStateError, match="No edit plan"):
        wf.advance_stage(pid, WorkflowStage.PREPARE_CAPCUT_PROJECT)
    _simple_plan(wf, pid, approve=False)
    with pytest.raises(WorkflowStateError, match="not approved"):
        wf.advance_stage(pid, WorkflowStage.PREPARE_CAPCUT_PROJECT)
    plan = _simple_plan(wf, pid, approve=True)
    (wf.project_dir(pid) / "assets/footage/s.mp4").unlink()  # the plan stops validating
    with pytest.raises(WorkflowStateError, match="no longer validates"):
        wf.advance_stage(pid, WorkflowStage.PREPARE_CAPCUT_PROJECT)
    st = wf.advance_stage(pid, WorkflowStage.PREPARE_CAPCUT_PROJECT, allow_unplanned=True)
    assert st.current_stage == WorkflowStage.PREPARE_CAPCUT_PROJECT and "without an approved plan" in st.accepted_risks[0]


def test_projects_without_the_flag_keep_working_as_before(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b").project_id
    assert wf.load_project(pid).require_edit_plan is False
    _advance(wf, pid, WorkflowStage.PREPARE_CAPCUT_PROJECT)


# ----------------------------------------------------------------------------- critique gate
def _crit(path_sha, revision=1, passed=True):
    return {"export": {"sha256": path_sha}, "plan_revision": revision, "passed": passed, "blocking_issue_count": 0 if passed else 2,
            "warning_count": 0, "unverified": [], "saved_to": "x"}


@needs_ffprobe
def test_completion_needs_a_passing_critique_of_this_export_and_plan_revision(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b", target_resolution="72x128", require_edit_plan=True).project_id
    _simple_plan(wf, pid)
    _advance(wf, pid, WorkflowStage.EXPORT_VERIFY)
    from tests.test_all import _capcut_export
    op, exp = _capcut_export(wf, pid)
    assert wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)["export_verified"]
    with pytest.raises(WorkflowStateError, match="not proof of a good edit"):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)
    sha = wf.load_project(pid).export_record.sha256
    wf.record_critique(pid, _crit(sha, passed=False))
    with pytest.raises(WorkflowStateError, match="not proof"):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)
    wf.record_critique(pid, _crit("0" * 64))  # critique of a different file
    with pytest.raises(WorkflowStateError, match="not proof"):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)
    wf.record_critique(pid, _crit(sha, revision=7))  # critique of a different plan revision
    with pytest.raises(WorkflowStateError, match="not proof"):
        wf.advance_stage(pid, WorkflowStage.COMPLETED)
    wf.record_critique(pid, _crit(sha, revision=1))
    assert wf.advance_stage(pid, WorkflowStage.COMPLETED).current_stage == WorkflowStage.COMPLETED
    st = wf.advance_stage(pid, WorkflowStage.REFINE_CORRECTIONS)
    assert st.last_critique["invalidated"] is True and not st.export_verified


@needs_ffprobe
def test_unreviewed_completion_is_possible_only_explicitly_and_is_recorded(tmp_path):
    wf = WorkflowManager(_cfg(tmp_path))
    pid = wf.init_project("p", "b", target_resolution="72x128", require_edit_plan=True).project_id
    _simple_plan(wf, pid)
    _advance(wf, pid, WorkflowStage.EXPORT_VERIFY)
    from tests.test_all import _capcut_export
    op, exp = _capcut_export(wf, pid)
    wf.verify_project_export(pid, exp, stable_seconds=0, export_operation_id=op.operation_id)
    st = wf.advance_stage(pid, WorkflowStage.COMPLETED, accept_unreviewed_edit=True)
    assert st.current_stage == WorkflowStage.COMPLETED and any("without a passing critique" in r for r in st.accepted_risks)


# ----------------------------------------------------------------------------- full pass through the MCP tool functions
@needs_ff
def test_end_to_end_through_mcp_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVE_WORKSPACE_DIR", str(tmp_path / "ws"))
    from mcp_servers import analysis_tools_server as an, workflow_tools_server as wfs
    for mod in (an, wfs):
        monkeypatch.setattr(mod, "_WF", None)
    monkeypatch.setattr(an, "_MM", None)
    from tests.media_factory import make_video, render_segments

    init = wfs.init_edit_project("Demo reel", "short street clips", project_id="demo", aspect_ratio="9:16", target_resolution="160x284", target_fps=25, target_duration_seconds=3.0)
    assert init["ok"] and init["project"]["require_edit_plan"] is True
    pdir = Path(init["project"] and (tmp_path / "ws" / "projects" / "demo"))
    footage = pdir / "assets" / "footage"
    a = make_video(footage / "a.mp4", [("testsrc2", 3.0)], audio=None)
    b = make_video(footage / "b.mp4", [("testsrc", 3.0)], audio=None)
    ref = make_video(tmp_path / "reference.mp4", [("testsrc2", 1.0), ("testsrc", 1.0), ("rgbtestsrc", 1.0)])

    assert an.analysis_status()["can_analyse_video"]
    r = an.analyze_reference_video("demo", str(ref))
    assert r["ok"] and r["editing_targets"]["average_shot_length"] > 0
    assert an.get_reference_profile("demo")["profile"]["editing_targets"]["aspect_ratio"] == "9:16"
    idx = an.index_footage("demo")
    assert idx["ok"] and len(idx["indexed"]) == 2 and not idx["failed"]
    ids = {Path(c["path"]).name: c["clip_id"] for c in idx["indexed"]}
    sheet = an.make_contact_sheet("demo", ids["a.mp4"])
    assert Path(sheet["contact_sheet"]).is_file()

    nothing = an.select_clips("demo", "busy street", 3.0)
    assert nothing["ok"] is False and any("annotation" in w for w in nothing["warnings"])
    for name in ("a.mp4", "b.mp4"):
        assert an.annotate_footage("demo", ids[name], 0, 3.0, "a busy street with people walking", ["street"], framing="good")["ok"]
    assert an.search_footage("demo", "street")["hits"]
    sel = an.select_clips("demo", "busy street", 3.0)
    assert sel["ok"] and sel["total_duration"] == pytest.approx(3.0, abs=0.1) and all(s["reasons"] for s in sel["sequence"])

    plan = an.build_edit_plan("demo")
    assert plan["ok"] and plan["validation"]["valid"], plan["validation"]
    bad = an.revise_edit_plan("demo", [{"op": "set_trim", "id": "c1", "out_s": 99}])
    assert bad["validation"]["valid"] is False
    assert an.approve_edit_plan("demo")["ok"] is False, "an invalid plan cannot be approved"
    fixed = an.revise_edit_plan("demo", [{"op": "set_trim", "id": "c1", "out_s": plan["clips"][0]["out_s"]}])
    assert fixed["validation"]["valid"] and fixed["capcut_steps_for_the_change"]
    assert an.approve_edit_plan("demo")["status"] == "approved"
    steps = an.get_capcut_steps("demo")["steps"]
    assert steps[0]["action"] == "import_media" and steps[-1]["action"] == "export"

    for s in ("2_research_media", "3_collect_organize", "4_prepare_capcut_project", "5_import_media", "6_desktop_edit", "7_preview_evaluate", "8_refine_corrections", "9_export_verify"):
        res = wfs.advance_workflow_stage("demo", s, allow_partial_media=False)
        assert res["ok"], res

    op = wfs.begin_export_operation("demo", "exports/final.mp4")
    assert op["ok"]
    wf = wfs._wf()
    time.sleep(0.05)
    final = pdir / "exports" / "final.mp4"
    P_plan = an.get_edit_plan("demo")["plan"]
    parts = [(Path(c["source_path"]), c["in_s"], c["out_s"]) for c in P_plan["clips"]]
    render_segments(final, parts, size="160x284", audio=None)  # stands in for CapCut's export
    shot = wf.capture_evidence("demo", "export_done", grab=lambda *a: Image.effect_noise((40, 30), 60))
    assert wfs.verify_edit_operation("demo", op["operation"]["operation_id"], "export complete dialog", [shot["relative_path"]])["ok"]
    blocked = wfs.advance_workflow_stage("demo", "10_completed")
    assert blocked["ok"] is False and "export" in blocked["error"].lower()
    ver = wfs.verify_export("demo", str(final), export_operation_id=op["operation"]["operation_id"])
    assert ver["ok"] and ver["provenance"] == "capcut_export"
    still = wfs.advance_workflow_stage("demo", "10_completed")
    assert still["ok"] is False and "not proof of a good edit" in still["error"]
    crit = an.critique_export("demo")
    assert crit["passed"], crit["issues"]
    done = wfs.advance_workflow_stage("demo", "10_completed")
    assert done["ok"] and done["project"]["current_stage"] == "10_completed"
    assert done["project"]["export_record"]["provenance"] == "capcut_export" and not done["project"]["accepted_risks"]


@needs_ff
def test_mcp_tool_errors_are_structured_and_actionable(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVE_WORKSPACE_DIR", str(tmp_path / "ws"))
    from mcp_servers import analysis_tools_server as an, workflow_tools_server as wfs
    for mod in (an, wfs):
        monkeypatch.setattr(mod, "_WF", None)
    wfs.init_edit_project("X", "brief", project_id="x")
    res = an.build_edit_plan("x")
    assert res["ok"] is False and "select_clips" in res["error"]
    assert an.annotate_footage("x", "nope", 0, 1, "d")["error_type"] == "NotFound"
    assert an.get_edit_plan("x")["ok"] is False
    assert an.analyze_reference_video("x", "missing.mp4")["ok"] is False
    assert an.critique_export("x")["ok"] is False
    traversal = an.get_edit_plan("../x")
    assert traversal["ok"] is False
