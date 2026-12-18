from __future__ import annotations
import time, uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence
from PIL import Image
from core.capture import capture_to_file, default_grab
from core.config import AppConfig
from core.errors import WorkflowStateError
from core.models import EditOperation, OperationStatus, ProjectState, WorkflowStage, utc_now_iso
from core.paths import normalize_project_name, project_path, validate_project_id
from core.verification import verify_export_video, verify_workspace_organization

STAGE_ORDER = list(WorkflowStage)
EVIDENCE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
# A screenshot used as evidence for an action that is being recorded in the same
# call must have been taken recently.
DIRECT_EVIDENCE_MAX_AGE_SECONDS = 600.0
CLOCK_SLACK_SECONDS = 2.0


class WorkflowManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.config.ensure_directories()

    def project_dir(self, pid: str) -> Path:
        return project_path(self.config.projects_dir, pid)

    def state_path(self, pid: str) -> Path:
        return self.project_dir(pid) / "project_state.json"

    def init_project(
        self, project_name: str, brief: str, project_id: str | None = None,
        aspect_ratio: str = "9:16", target_resolution: str = "1080x1920",
        target_fps: int = 30, target_duration_seconds: float | None = None,
        reference_notes: list[str] | None = None,
    ) -> ProjectState:
        if not brief.strip():
            raise WorkflowStateError("Brief cannot be empty.")
        pid = normalize_project_name(project_id or project_name)
        if not pid:
            raise WorkflowStateError("Invalid project name.")
        validate_project_id(pid)
        if self.state_path(pid).is_file():
            raise WorkflowStateError(f"Project '{pid}' already exists.")
        for sub in ("assets/footage", "assets/music", "assets/sfx", "assets/other", "exports", "screenshots"):
            (self.project_dir(pid) / sub).mkdir(parents=True, exist_ok=True)
        st = ProjectState(
            project_id=pid, project_name=project_name.strip(), brief=brief.strip(),
            aspect_ratio=aspect_ratio, target_resolution=target_resolution,
            target_fps=target_fps, target_duration_seconds=target_duration_seconds,
            reference_notes=list(reference_notes or []),
        )
        self._save(st)
        return st

    def load_project(self, pid: str) -> ProjectState:
        p = self.state_path(pid)
        if not p.is_file():
            raise WorkflowStateError(f"Project '{pid}' not found.")
        return ProjectState.model_validate_json(p.read_text(encoding="utf-8"))

    def list_projects(self) -> list[dict[str, Any]]:
        out = []
        for child in sorted(self.config.projects_dir.iterdir()) if self.config.projects_dir.is_dir() else []:
            sf = child / "project_state.json"
            if sf.is_file():
                s = ProjectState.model_validate_json(sf.read_text(encoding="utf-8"))
                out.append({"project_id": s.project_id, "project_name": s.project_name, "current_stage": s.current_stage.value, "export_verified": s.export_verified})
        return out

    def _save(self, st: ProjectState) -> None:
        st.updated_at = utc_now_iso()
        target = self.state_path(st.project_id)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(st.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(target)  # atomic: a crash cannot leave a half-written state file

    def advance_stage(self, pid: str, next_stage: WorkflowStage, capcut_project_name: str | None = None) -> ProjectState:
        st = self.load_project(pid)
        cur_i, nxt_i = STAGE_ORDER.index(st.current_stage), STAGE_ORDER.index(next_stage)
        if nxt_i > cur_i + 1:
            raise WorkflowStateError(f"Cannot skip from {st.current_stage.value} to {next_stage.value}.")
        if next_stage == WorkflowStage.COMPLETED and not st.export_verified:
            raise WorkflowStateError("Cannot complete project before verify_export succeeds.")
        if nxt_i > cur_i and st.current_stage not in st.completed_stages:
            st.completed_stages.append(st.current_stage)
        if nxt_i < STAGE_ORDER.index(WorkflowStage.EXPORT_VERIFY) and st.export_verified:
            # Looping back to edit invalidates the earlier export: it must be re-exported and re-verified.
            st.export_verified = False
        st.current_stage = next_stage
        if capcut_project_name:
            st.capcut_project_name = capcut_project_name
        self._save(st)
        return st

    # ---------------------------------------------------------------- evidence
    def _resolve_evidence_files(self, pid: str, files: Sequence[str] | None, newer_than_epoch: float | None = None,
                                max_age_seconds: float | None = None) -> list[str]:
        '''Check evidence files exist inside the project, are non-empty/valid and fresh.

        Returns them as project-relative POSIX paths.
        '''
        proj = self.project_dir(pid).resolve()
        resolved: list[str] = []
        for f in files or []:
            p = Path(f)
            p = (p if p.is_absolute() else proj / p).resolve()
            try:
                rel = p.relative_to(proj)
            except ValueError:
                raise WorkflowStateError(f"Evidence file {f!r} is outside the project directory.") from None
            if not p.is_file():
                raise WorkflowStateError(f"Evidence file not found: {f}")
            stat = p.stat()
            if stat.st_size == 0:
                raise WorkflowStateError(f"Evidence file is empty: {f}")
            if p.suffix.lower() in EVIDENCE_IMAGE_SUFFIXES:
                try:
                    with Image.open(p) as im:
                        im.verify()
                except Exception as exc:
                    raise WorkflowStateError(f"Evidence image is not a readable image ({f}): {exc}") from None
            if newer_than_epoch is not None and stat.st_mtime < newer_than_epoch - CLOCK_SLACK_SECONDS:
                raise WorkflowStateError(
                    f"Evidence file {f} predates the action it should prove. Capture a fresh screenshot after the action.")
            if max_age_seconds is not None and time.time() - stat.st_mtime > max_age_seconds:
                raise WorkflowStateError(f"Evidence file {f} is older than {int(max_age_seconds)}s; capture a fresh one.")
            resolved.append(rel.as_posix())
        return resolved

    @staticmethod
    def _need_evidence(evidence: str | None, files: list[str], what: str) -> None:
        if not (evidence and evidence.strip()):
            raise WorkflowStateError(f"{what} requires a written description of what the evidence shows.")
        if not files:
            raise WorkflowStateError(
                f"{what} requires at least one evidence file (e.g. a screenshot saved with capture_screen) "
                "stored inside the project directory.")

    def record_operation(self, pid: str, action: str, description: str, status: OperationStatus = OperationStatus.EXECUTED_UNVERIFIED,
                         evidence: str | None = None, error: str | None = None, recovery_action: str | None = None,
                         evidence_files: Sequence[str] | None = None) -> EditOperation:
        files: list[str] = []
        if evidence_files:
            files = self._resolve_evidence_files(pid, evidence_files, max_age_seconds=DIRECT_EVIDENCE_MAX_AGE_SECONDS)
        if status == OperationStatus.VERIFIED:
            self._need_evidence(evidence, files, "Marking VERIFIED")
        st = self.load_project(pid)
        op = EditOperation(
            operation_id=f"op_{uuid.uuid4().hex[:10]}", stage=st.current_stage,
            action=action.strip(), description=description.strip(), status=status,
            evidence=evidence.strip() if evidence else None, evidence_files=files,
            error=error.strip() if error else None,
            recovery_action=recovery_action.strip() if recovery_action else None,
        )
        st.operations.append(op)
        self._save(st)
        return op

    def verify_operation(self, pid: str, op_id: str, evidence: str, evidence_files: Sequence[str] | None = None) -> EditOperation:
        st = self.load_project(pid)
        for op in st.operations:
            if op.operation_id == op_id:
                created = datetime.fromisoformat(op.created_at).timestamp()
                files = self._resolve_evidence_files(pid, evidence_files, newer_than_epoch=created)
                self._need_evidence(evidence, files, "Verification")
                op.status, op.evidence, op.evidence_files, op.updated_at = (
                    OperationStatus.VERIFIED, evidence.strip(), files, utc_now_iso())
                self._save(st)
                return op
        raise WorkflowStateError(f"Operation '{op_id}' not found.")

    def mark_recovery(self, pid: str, op_id: str, error: str, recovery_action: str, recovered: bool, evidence: str | None = None,
                      evidence_files: Sequence[str] | None = None) -> EditOperation:
        st = self.load_project(pid)
        for op in st.operations:
            if op.operation_id == op_id:
                files: list[str] = []
                if recovered:
                    if not recovery_action.strip():
                        raise WorkflowStateError("RECOVERED requires a recovery_action.")
                    files = self._resolve_evidence_files(pid, evidence_files, max_age_seconds=DIRECT_EVIDENCE_MAX_AGE_SECONDS)
                    self._need_evidence(evidence, files, "Marking RECOVERED")
                elif evidence_files:
                    files = self._resolve_evidence_files(pid, evidence_files)
                op.error, op.recovery_action = error.strip(), recovery_action.strip()
                op.evidence = evidence.strip() if evidence else op.evidence
                if files:
                    op.evidence_files = files
                op.status = OperationStatus.RECOVERED if recovered else OperationStatus.FAILED
                op.updated_at = utc_now_iso()
                self._save(st)
                return op
        raise WorkflowStateError(f"Operation '{op_id}' not found.")

    def capture_evidence(self, pid: str, label: str, region: Sequence[int] | None = None,
                         grab: Callable[..., Image.Image] = default_grab) -> dict[str, Any]:
        '''Save a real screenshot of the desktop into the project's screenshots/ folder.'''
        self.load_project(pid)  # must exist
        info = capture_to_file(self.project_dir(pid) / "screenshots", label, region, grab)
        info["relative_path"] = Path(info["path"]).resolve().relative_to(self.project_dir(pid).resolve()).as_posix()
        return info

    # ------------------------------------------------------------------ export
    def verify_project_export(self, pid: str, export_path: str | Path, min_duration_seconds: float | None = None,
                              max_duration_seconds: float | None = None, require_audio: bool = False,
                              stable_seconds: float = 1.0) -> dict[str, Any]:
        st = self.load_project(pid)
        ew = eh = None
        if "x" in st.target_resolution.lower():
            a, b = st.target_resolution.lower().split("x", 1)
            if a.isdigit() and b.isdigit():
                ew, eh = int(a), int(b)
        val = verify_export_video(export_path, self.config.ffprobe_path, min_duration_seconds, max_duration_seconds,
                                  require_audio, ew, eh, ffmpeg_path=self.config.ffmpeg_path, stable_seconds=stable_seconds)
        st.export_path = str(Path(export_path).resolve())
        st.export_verified = val.valid
        self._save(st)
        return {"project_id": pid, "export_verified": val.valid, "validation": val.model_dump(mode="json")}

    def audit_workspace(self, pid: str) -> dict[str, Any]:
        return verify_workspace_organization(self.project_dir(pid))
