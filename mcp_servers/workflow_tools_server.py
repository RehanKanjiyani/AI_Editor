from __future__ import annotations
import logging, platform, sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import AppConfig
from core.models import OperationStatus, WorkflowStage
from core.verification import compare_ui_screenshots
from core.workflow import WorkflowManager
from mcp_servers.common import guarded
from mcp_servers.stdio_fallback import create_mcp_server, mcp_backend

logging.basicConfig(stream=sys.stderr, level=logging.INFO)
_WF: WorkflowManager | None = None

def _wf() -> WorkflowManager:
    global _WF
    if _WF is None:
        _WF = WorkflowManager(AppConfig.from_env(project_root=ROOT))
    return _WF

mcp = create_mcp_server("workflow-tools", "10-stage CapCut editing workflow state, evidence-gated action ledger, screenshot capture/diffing, and export verification.")

def _resolve(project_id: str | None, p: str) -> Path:
    path = Path(p)
    if path.is_absolute() or not project_id:
        return path
    return _wf().project_dir(project_id) / path

@mcp.tool()
@guarded
def environment_status() -> dict[str, Any]:
    '''Report tool availability: MCP backend, ffprobe/ffmpeg, workspace, which optional API keys are set (never their values).'''
    c = _wf().config
    return {"ok": True, "python": sys.version.split()[0], "platform": platform.platform(), "mcp_backend": mcp_backend(),
            "ffprobe": c.ffprobe_path, "ffmpeg": c.ffmpeg_path, "workspace_dir": str(c.workspace_dir),
            "api_keys_configured": {"pexels": bool(c.pexels_api_key), "pixabay": bool(c.pixabay_api_key),
                                    "freesound": bool(c.freesound_api_key), "jamendo": bool(c.jamendo_client_id)}}

@mcp.tool()
@guarded
def init_edit_project(project_name: str, brief: str, project_id: str | None = None, aspect_ratio: str = "9:16", target_resolution: str = "1080x1920", target_fps: int = 30, target_duration_seconds: float | None = None, reference_notes: list[str] | None = None) -> dict[str, Any]:
    '''Initialize a new editing project workspace and state file.'''
    return {"ok": True, "project": _wf().init_project(project_name, brief, project_id, aspect_ratio, target_resolution, target_fps, target_duration_seconds, reference_notes).model_dump(mode="json")}

@mcp.tool()
@guarded
def list_edit_projects() -> dict[str, Any]:
    '''List all initialized projects.'''
    return {"ok": True, "projects": _wf().list_projects()}

@mcp.tool()
@guarded
def get_project_state(project_id: str) -> dict[str, Any]:
    '''Get current project workflow stage and operations ledger.'''
    return {"ok": True, "project": _wf().load_project(project_id).model_dump(mode="json")}

@mcp.tool()
@guarded
def advance_workflow_stage(project_id: str, next_stage: str, capcut_project_name: str | None = None) -> dict[str, Any]:
    '''Advance one stage (or loop back for corrections). Looping back before 9_export_verify clears export_verified.'''
    return {"ok": True, "project": _wf().advance_stage(project_id, WorkflowStage(next_stage), capcut_project_name).model_dump(mode="json")}

@mcp.tool()
@guarded
def capture_screen(project_id: str, label: str, region: list[int] | None = None) -> dict[str, Any]:
    '''Save a real screenshot of the desktop to <project>/screenshots/NNNN_<label>.png and return its path.

    Use the returned `relative_path` as evidence_files for record/verify calls, and the `path` values with
    verify_ui_change. region = [left, top, right, bottom] in virtual-desktop pixels. Check `appears_blank`:
    a blank capture (locked screen / minimised RDP) is not evidence of anything.
    '''
    return {"ok": True, **_wf().capture_evidence(project_id, label, region)}

@mcp.tool()
@guarded
def record_edit_operation(project_id: str, action: str, description: str, status: str = "executed_unverified", evidence: str | None = None, evidence_files: list[str] | None = None) -> dict[str, Any]:
    '''Log a CapCut desktop action. status=verified requires `evidence` text AND evidence_files (screenshots saved via capture_screen).'''
    return {"ok": True, "operation": _wf().record_operation(project_id, action, description, OperationStatus(status), evidence, evidence_files=evidence_files).model_dump(mode="json")}

@mcp.tool()
@guarded
def verify_edit_operation(project_id: str, operation_id: str, evidence: str, evidence_files: list[str]) -> dict[str, Any]:
    '''Mark a logged action VERIFIED. evidence_files must exist inside the project and be newer than the logged action.'''
    return {"ok": True, "operation": _wf().verify_operation(project_id, operation_id, evidence, evidence_files).model_dump(mode="json")}

@mcp.tool()
@guarded
def record_operation_recovery(project_id: str, operation_id: str, error: str, recovery_action: str, recovered: bool, evidence: str | None = None, evidence_files: list[str] | None = None) -> dict[str, Any]:
    '''Record a failed UI action and its recovery outcome. recovered=true requires evidence text and evidence_files.'''
    return {"ok": True, "operation": _wf().mark_recovery(project_id, operation_id, error, recovery_action, recovered, evidence, evidence_files).model_dump(mode="json")}

@mcp.tool()
@guarded
def verify_ui_change(before_screenshot_path: str, after_screenshot_path: str, min_changed_ratio: float = 0.002, region: list[int] | None = None, project_id: str | None = None) -> dict[str, Any]:
    '''Compare two saved screenshots (same pixel size) to confirm an input changed the UI.

    region = [left, top, right, bottom] limits the comparison (e.g. to the timeline). If project_id is given,
    relative paths resolve inside that project. Returns comparable=false if the sizes differ.
    '''
    res = compare_ui_screenshots(_resolve(project_id, before_screenshot_path), _resolve(project_id, after_screenshot_path), min_changed_ratio, region)
    return {"ok": True, **res}

@mcp.tool()
@guarded
def verify_export(project_id: str, export_path: str, min_duration_seconds: float | None = None, max_duration_seconds: float | None = None, require_audio: bool = False) -> dict[str, Any]:
    '''Verify CapCut's exported video with ffprobe (required) and a full ffmpeg decode check; must succeed before 10_completed.'''
    res = _wf().verify_project_export(project_id, export_path, min_duration_seconds, max_duration_seconds, require_audio)
    return {"ok": res["export_verified"], **res}

@mcp.tool()
@guarded
def audit_project_workspace(project_id: str) -> dict[str, Any]:
    '''Audit project directories, state, and manifest integrity.'''
    rep = _wf().audit_workspace(project_id)
    return {"ok": rep["valid"], **rep}

if __name__ == "__main__":
    mcp.run(transport="stdio")
