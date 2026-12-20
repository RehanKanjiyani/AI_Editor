from __future__ import annotations
import hashlib, json, time, uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence
from PIL import Image
from core.capture import capture_to_file, default_grab
from core.config import AppConfig
from core.errors import WorkflowStateError
from core.models import (EditOperation, ExportProvenance, ExportRecord, OperationStatus, ProjectState,
                         WorkflowStage, utc_now_iso)
from core.paths import normalize_project_name, project_path, validate_project_id
from core.verification import is_fully_verified, verify_export_video, verify_workspace_organization

STAGE_ORDER = list(WorkflowStage)
EVIDENCE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
EVIDENCE_IMAGE_FORMATS = {"PNG", "JPEG", "BMP", "WEBP"}   # what PIL must actually detect inside the file
# A screenshot used as evidence for an action that is being recorded in the same
# call must have been taken recently.
DIRECT_EVIDENCE_MAX_AGE_SECONDS = 600.0
CLOCK_SLACK_SECONDS = 2.0
EVIDENCE_ORDER_TOLERANCE_SECONDS = 0.05   # filesystem timestamp granularity only; no clock-skew allowance
EXPORT_FILE_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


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
        reference_notes: list[str] | None = None, require_edit_plan: bool = False,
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
            reference_notes=list(reference_notes or []), require_edit_plan=require_edit_plan,
        )
        self._save(st)
        return st

    def load_project(self, pid: str) -> ProjectState:
        p = self.state_path(pid)
        if not p.is_file():
            raise WorkflowStateError(f"Project '{pid}' not found.")
        st = ProjectState.model_validate_json(p.read_text(encoding="utf-8"))
        self._heal(st)
        return st

    @staticmethod
    def _heal(st: ProjectState) -> None:
        '''Drop completion records that cannot be true for the current stage (e.g. a state file written before
        rollbacks invalidated them). Never *adds* completion.'''
        cur = STAGE_ORDER.index(st.current_stage)
        st.completed_stages = [x for x in st.completed_stages if STAGE_ORDER.index(x) < cur]
        st.stage_completed_at = {k: v for k, v in st.stage_completed_at.items()
                                 if WorkflowStage(k) in st.completed_stages}
        if st.export_verified and (st.export_record is None or not st.export_record.verified
                                   or cur < STAGE_ORDER.index(WorkflowStage.EXPORT_VERIFY)):
            st.export_verified = False

    def stage_consistency(self, st: ProjectState) -> list[str]:
        '''Problems that make the stage/completion record untrustworthy. Empty list = consistent.'''
        issues: list[str] = []
        cur = STAGE_ORDER.index(st.current_stage)
        done = {STAGE_ORDER.index(x) for x in st.completed_stages}
        for i in range(cur):
            if i not in done:
                issues.append(f"stage {STAGE_ORDER[i].value} precedes the current stage but is not recorded as completed")
        for i in done:
            if i >= cur:
                issues.append(f"stage {STAGE_ORDER[i].value} is recorded completed but is not before the current stage")
        if st.current_stage == WorkflowStage.COMPLETED and not (st.export_verified and st.export_record and st.export_record.verified):
            issues.append("project is 10_completed without a verified export record")
        return issues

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

    def advance_stage(self, pid: str, next_stage: WorkflowStage, capcut_project_name: str | None = None,
                      allow_partial_media: bool = False, accept_external_export: bool = False,
                      allow_unplanned: bool = False, accept_unreviewed_edit: bool = False) -> ProjectState:
        st = self.load_project(pid)
        cur_i, nxt_i = STAGE_ORDER.index(st.current_stage), STAGE_ORDER.index(next_stage)
        if nxt_i > cur_i + 1:
            raise WorkflowStateError(f"Cannot skip from {st.current_stage.value} to {next_stage.value}.")
        if nxt_i > cur_i:
            self._check_prerequisites(st, pid, next_stage, allow_partial_media, accept_external_export, allow_unplanned, accept_unreviewed_edit)
            if st.current_stage not in st.completed_stages:
                st.completed_stages.append(st.current_stage)
                st.stage_completed_at[st.current_stage.value] = utc_now_iso()
        elif nxt_i < cur_i:
            self._rollback(st, next_stage)
        st.current_stage = next_stage
        if capcut_project_name:
            st.capcut_project_name = capcut_project_name
        self._heal(st)
        self._save(st)
        return st

    def plan_gate_problem(self, pid: str) -> str | None:
        '''None when an approved, currently-valid edit plan exists; otherwise why not.'''
        from core.analysis.common import read_json
        from core.planner import PlanError, load_plan, validate_plan
        pdir = self.project_dir(pid)
        try:
            plan = load_plan(pdir)
        except PlanError as exc:
            return str(exc)
        if plan.status != "approved":
            return f"The edit plan (revision {plan.revision}) is not approved. Validate it and call approve_edit_plan."
        val = validate_plan(plan, read_json(pdir / "analysis" / "footage_index.json", None), read_json(pdir / "assets_manifest.json", None))
        if not val["valid"]:
            return "The approved plan no longer validates: " + "; ".join(val["errors"][:3])
        return None

    def record_critique(self, pid: str, critique: dict[str, Any]) -> ProjectState:
        st = self.load_project(pid)
        st.last_critique = {"export_sha256": critique["export"]["sha256"], "plan_revision": critique["plan_revision"], "passed": bool(critique["passed"]),
                            "blocking_issue_count": critique["blocking_issue_count"], "warning_count": critique["warning_count"],
                            "unverified": critique.get("unverified", []), "saved_to": critique.get("saved_to"), "at": utc_now_iso(), "invalidated": False}
        self._save(st)
        return st

    def _check_prerequisites(self, st: ProjectState, pid: str, target: WorkflowStage, allow_partial_media: bool,
                             accept_external_export: bool, allow_unplanned: bool = False, accept_unreviewed_edit: bool = False) -> None:
        leaving = st.current_stage
        if st.require_edit_plan and leaving == WorkflowStage.COLLECT_ORGANIZE:
            problem = self.plan_gate_problem(pid)
            if problem and not allow_unplanned:
                raise WorkflowStateError(f"Cannot start CapCut work without an approved edit plan: {problem} "
                                         "(allow_unplanned=True proceeds knowingly and is recorded).")
            if problem:
                st.accepted_risks.append(f"started CapCut work without an approved plan ({problem})")
        if leaving == WorkflowStage.COLLECT_ORGANIZE and not allow_partial_media:
            partial = self.partially_verified_assets(pid)
            if partial:
                raise WorkflowStateError(
                    f"{len(partial)} collected asset(s) are only header-checked (no ffprobe), not fully verified: "
                    f"{partial[:5]}. Install ffprobe and re-download/re-verify them, or pass allow_partial_media=True "
                    "to proceed knowingly.")
        if target == WorkflowStage.COMPLETED:
            rec = st.export_record
            if not (st.export_verified and rec and rec.verified):
                raise WorkflowStateError("Cannot complete project before verify_export succeeds for the current edit.")
            if st.require_edit_plan:
                crit = st.last_critique
                reviewed = bool(crit and not crit.get("invalidated") and crit["export_sha256"] == rec.sha256 and crit["passed"])
                if reviewed:
                    plan_problem = self.plan_gate_problem(pid)
                    from core.planner import load_plan
                    reviewed = crit["plan_revision"] == load_plan(self.project_dir(pid)).revision if plan_problem is None else False
                if not reviewed and not accept_unreviewed_edit:
                    raise WorkflowStateError(
                        "A successful export is not proof of a good edit. Run critique_export on this exact export with the current plan "
                        "revision and fix every blocking issue, or pass accept_unreviewed_edit=True to complete knowingly (recorded).")
                if not reviewed:
                    st.accepted_risks.append("completed without a passing critique of the current export")
            if rec.provenance == ExportProvenance.EXTERNAL and not accept_external_export:
                raise WorkflowStateError(
                    "The verified file was imported as an EXTERNAL export, not produced by CapCut in this project. "
                    "Pass accept_external_export=True to complete anyway; the project will keep recording that "
                    "provenance.")

    def _rollback(self, st: ProjectState, target: WorkflowStage) -> None:
        '''Moving back to an earlier stage makes everything that depended on later stages stale.'''
        t_i = STAGE_ORDER.index(target)
        dropped = [x.value for x in st.completed_stages if STAGE_ORDER.index(x) >= t_i]
        st.completed_stages = [x for x in st.completed_stages if STAGE_ORDER.index(x) < t_i]
        st.stage_completed_at = {k: v for k, v in st.stage_completed_at.items() if WorkflowStage(k) in st.completed_stages}
        invalidated = 0
        for op in st.operations:
            if STAGE_ORDER.index(op.stage) > t_i and not op.invalidated:
                op.invalidated, op.invalidated_reason = True, f"rolled back from {st.current_stage.value} to {target.value}"
                op.updated_at = utc_now_iso()
                invalidated += 1
        export_reset = bool(st.export_verified or (st.export_record and st.export_record.verified))
        if t_i < STAGE_ORDER.index(WorkflowStage.EXPORT_VERIFY):
            st.export_verified = False
            if st.export_record:
                st.export_record.verified = False
                st.export_record.problems.append(f"invalidated by rollback to {target.value}: re-export and re-verify")
        if st.last_critique and t_i < STAGE_ORDER.index(WorkflowStage.EXPORT_VERIFY):
            st.last_critique["invalidated"] = True
        st.rollbacks.append({"at": utc_now_iso(), "from": st.current_stage.value, "to": target.value,
                             "completed_stages_dropped": dropped, "operations_invalidated": invalidated,
                             "export_invalidated": export_reset})

    def partially_verified_assets(self, pid: str) -> list[str]:
        mf = self.project_dir(pid) / "assets_manifest.json"
        if not mf.is_file():
            return []
        try:
            items = json.loads(mf.read_text(encoding="utf-8")).get("assets") or []
        except (ValueError, OSError):
            return []
        return [str(a.get("local_path")) for a in items if not is_fully_verified(a.get("verification_level"))]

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
                         evidence_files: Sequence[str] | None = None, plan_item: str | None = None,
                         expected_destination: str | None = None, expected_destination_kind: str | None = None) -> EditOperation:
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
            recovery_action=recovery_action.strip() if recovery_action else None, plan_item=plan_item,
            expected_destination=expected_destination, expected_destination_kind=expected_destination_kind,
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
    def begin_export_operation(self, pid: str, destination: str, description: str | None = None) -> EditOperation:
        '''Record that a CapCut export is about to be started (before clicking Export in CapCut).

        The returned operation id is later passed to verify_project_export so the file can be tied to this
        action: it must have been written AFTER this operation was recorded.
        '''
        st = self.load_project(pid)
        if st.current_stage != WorkflowStage.EXPORT_VERIFY:
            raise WorkflowStateError(f"Exports are recorded in stage 9_export_verify (current: {st.current_stage.value}).")
        if not destination.strip():
            raise WorkflowStateError("destination (the folder/file chosen in CapCut's export dialog) is required.")
        dest = Path(destination.strip()).expanduser()
        # A relative destination is taken relative to the project folder (and stored resolved/absolute).
        resolved = (dest if dest.is_absolute() else self.project_dir(pid) / dest).resolve()
        kind = "file" if resolved.suffix.lower() in EXPORT_FILE_SUFFIXES else ("directory" if resolved.is_dir() or not resolved.suffix else "file")
        return self.record_operation(pid, "export", (description or "Export from CapCut") + f" -> {resolved}",
                                     OperationStatus.EXECUTED_UNVERIFIED, expected_destination=str(resolved),
                                     expected_destination_kind=kind)

    def _other_known_media_hashes(self, pid: str) -> set[str]:
        mf = self.project_dir(pid) / "assets_manifest.json"
        try:
            return {a["sha256"] for a in json.loads(mf.read_text(encoding="utf-8")).get("assets", []) if a.get("sha256")}
        except (OSError, ValueError, KeyError):
            return set()

    def _export_evidence_problems(self, pid: str, evidence_files: Sequence[str], export_file: Path) -> list[str]:
        '''Re-check, at export verification time, the screenshots attached to the export operation: each must still exist, be a
        readable non-empty image and lie inside the project, and at least one must have been captured AFTER the exported file
        finished being written (its last-modified time), not merely after the operation was created.'''
        problems: list[str] = []
        proj = self.project_dir(pid).resolve()
        written_at = export_file.stat().st_mtime if export_file.is_file() else None
        valid: list[tuple[str, float]] = []
        for f in evidence_files:
            p = Path(f)
            p = (p if p.is_absolute() else proj / p).resolve()
            try:
                p.relative_to(proj)
            except ValueError:
                problems.append(f"Evidence file {f} is outside the project directory ({proj}). Capture the export-complete screen again with "
                                "capture_screen (it saves inside the project) and re-verify the export operation with that file.")
                continue
            if not p.is_file():
                problems.append(f"Evidence file {f} no longer exists. Capture the export-complete screen again with capture_screen and "
                                "re-verify the export operation (verify_edit_operation) with the new file.")
                continue
            if p.suffix.lower() not in EVIDENCE_IMAGE_SUFFIXES:
                problems.append(f"Evidence file {f} is not an image ({p.suffix or 'no extension'}; accepted: {', '.join(sorted(EVIDENCE_IMAGE_SUFFIXES))}). "
                                "Export evidence must be a screenshot: capture the export-complete screen again with capture_screen and "
                                "re-verify the export operation with that screenshot only.")
                continue
            try:
                if p.stat().st_size == 0:
                    raise ValueError("file is empty")
                with Image.open(p) as im:
                    fmt = im.format
                    im.verify()
                if fmt not in EVIDENCE_IMAGE_FORMATS:
                    raise ValueError(f"image format {fmt} is not accepted")
            except Exception as exc:
                problems.append(f"Evidence file {f} is not a readable image ({exc}). Capture the export-complete screen again with "
                                "capture_screen and re-verify the export operation with the new file.")
                continue
            valid.append((f, p.stat().st_mtime))
        if written_at is not None and valid and not any(m >= written_at - EVIDENCE_ORDER_TOLERANCE_SECONDS for _, m in valid):
            problems.append("Every evidence screenshot was captured BEFORE the exported file finished writing (file last written "
                            f"{datetime.fromtimestamp(written_at).astimezone().isoformat(timespec='seconds')}; newest screenshot "
                            f"{datetime.fromtimestamp(max(m for _, m in valid)).astimezone().isoformat(timespec='seconds')}). Wait until CapCut "
                            "reports the export finished, capture a new screenshot with capture_screen, and re-verify the export "
                            "operation with it (verify_edit_operation).")
        return problems

    def verify_project_export(self, pid: str, export_path: str | Path, min_duration_seconds: float | None = None,
                              max_duration_seconds: float | None = None, require_audio: bool = False,
                              stable_seconds: float = 1.0, provenance: str = "capcut",
                              export_operation_id: str | None = None, external_note: str | None = None) -> dict[str, Any]:
        '''Verify an exported video AND where it came from.

        provenance="capcut" (default): the file must be structurally valid (ffprobe + decode), tied to a recorded
        export operation that has screenshot evidence, written after that operation began, and must not be
        byte-identical to a collected source asset. A valid video alone is NOT proof of a CapCut export.
        provenance="external": the file is structurally verified and recorded as an externally supplied
        export (external_note required); it never claims to come from CapCut.
        '''
        st = self.load_project(pid)
        try:
            prov = {"capcut": ExportProvenance.CAPCUT, "external": ExportProvenance.EXTERNAL}[provenance]
        except KeyError:
            raise WorkflowStateError("provenance must be 'capcut' or 'external'.") from None
        ew = eh = None
        if "x" in st.target_resolution.lower():
            a, b = st.target_resolution.lower().split("x", 1)
            if a.isdigit() and b.isdigit():
                ew, eh = int(a), int(b)
        path = Path(export_path)
        val = verify_export_video(path, self.config.ffprobe_path, min_duration_seconds, max_duration_seconds,
                                  require_audio, ew, eh, ffmpeg_path=self.config.ffmpeg_path, stable_seconds=stable_seconds)
        problems: list[str] = list(val.errors)
        sha = size = mtime = None
        evidence_files: list[str] = []
        if path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for block in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(block)
            sha, size = h.hexdigest(), path.stat().st_size
            mtime = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
            if sha in self._other_known_media_hashes(pid):
                problems.append("The file is byte-identical to a collected source asset: that is not an edited export.")
        if prov == ExportProvenance.CAPCUT:
            if st.current_stage != WorkflowStage.EXPORT_VERIFY:
                problems.append(f"Export verification happens in 9_export_verify (current: {st.current_stage.value}).")
            op = next((o for o in st.operations if o.operation_id == export_operation_id), None) if export_operation_id else None
            if op is None:
                problems.append("No export_operation_id: call begin_export_operation before exporting in CapCut and pass its id. "
                                "To register a file that did not come from CapCut here, use provenance='external'.")
            elif op.action != "export" or op.invalidated:
                problems.append(f"Operation {op.operation_id} is not a current export operation.")
            else:
                if op.status != OperationStatus.VERIFIED:
                    problems.append(f"The export operation is {op.status.value}, not verified: capture the export-complete screen and "
                                    "call verify_edit_operation on it first.")
                if not op.evidence_files:
                    problems.append("The export operation has no screenshot evidence: capture the export-complete state "
                                    "and attach it with verify_edit_operation.")
                evidence_files = list(op.evidence_files)
                problems += self._export_evidence_problems(pid, evidence_files, path)
                if not op.expected_destination:
                    problems.append("The export operation has no structured destination (recorded before this check existed); "
                                    "record a new one with begin_export_operation.")
                else:
                    exp = Path(op.expected_destination)
                    actual = path.resolve()
                    if op.expected_destination_kind == "directory":
                        if actual.parent != exp:
                            problems.append(f"The file is in {actual.parent}, but the export was recorded as going to folder {exp}.")
                    elif actual != exp:
                        problems.append(f"The file is {actual}, but the export was recorded as going to {exp}.")
                if path.is_file() and path.stat().st_mtime < datetime.fromisoformat(op.created_at).timestamp() - CLOCK_SLACK_SECONDS:
                    problems.append("The file was last written BEFORE the export operation was recorded, so this export "
                                    "step did not produce it.")
        else:
            if not (external_note and external_note.strip()):
                problems.append("external_note (who/what produced the file) is required for an external export.")
        ok = not problems
        rec = ExportRecord(
            path=str(path.resolve()), provenance=prov, export_operation_id=export_operation_id,
            evidence_files=evidence_files, file_size_bytes=size or 0, file_mtime=mtime, sha256=sha,
            verification_level=val.verification_level, structurally_valid=val.valid, verified=ok, problems=problems,
            note=external_note.strip() if external_note else None)
        st.export_record, st.export_path, st.export_verified = rec, str(path.resolve()), ok
        self._save(st)
        return {"project_id": pid, "export_verified": ok, "provenance": prov.value, "problems": problems,
                "export_record": rec.model_dump(mode="json"), "validation": val.model_dump(mode="json")}

    def audit_workspace(self, pid: str) -> dict[str, Any]:
        res = verify_workspace_organization(self.project_dir(pid))
        issues = self.stage_consistency(self.load_project(pid))
        res["stage_consistency_issues"] = issues
        if issues:
            res["valid"] = False
        return res
