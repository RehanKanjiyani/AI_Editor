from __future__ import annotations
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

class MediaType(str, Enum):
    VIDEO = "video"
    MUSIC = "music"
    SFX = "sfx"
    IMAGE = "image"
    OTHER = "other"

class MediaAsset(BaseModel):
    provider: str
    provider_id: str
    media_type: MediaType
    title: str
    source_url: str
    download_url: str
    file_extension: str = ".mp4"
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    author: str | None = None
    license: str | None = None
    tags: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)

    @property
    def canonical_key(self) -> str:
        return f"{self.provider.lower()}:{self.provider_id}"

    @property
    def record_key(self) -> str:
        '''Key of the downloaded-asset record. The same provider id can legitimately be downloaded as two
        different media types (a Freesound sound used as music AND as an SFX), so non-video assets carry
        their media type in the key and the two records never overwrite each other.'''
        return self.canonical_key if self.media_type == MediaType.VIDEO else f"{self.canonical_key}:{self.media_type.value}"

class DownloadedAssetRecord(BaseModel):
    canonical_key: str
    provider: str
    provider_id: str
    media_type: MediaType
    title: str
    source_url: str
    download_url: str
    local_path: str
    sha256: str
    file_size_bytes: int
    license: str | None = None
    author: str | None = None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    downloaded_at: str = Field(default_factory=utc_now_iso)
    verified: bool = False  # kept for compatibility: True only when verification_level is structure/decoded
    verification_level: str = "none"
    fully_verified: bool = False
    verification_details: dict[str, Any] = Field(default_factory=dict)

class MediaValidationResult(BaseModel):
    path: str
    exists: bool
    valid: bool
    file_size_bytes: int = 0
    detected_container: str | None = None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    has_video: bool = False
    has_audio: bool = False
    used_ffprobe: bool = False
    # How much was actually checked (see core.verification.VERIFICATION_LEVELS):
    #   none      invalid / not checked
    #   header    file signature and size only: a truncated or garbage file with a good header passes this
    #   structure container parsed (ffprobe, or the stdlib WAV reader): streams and duration are real
    #   decoded   every frame/sample decoded by FFmpeg without error
    verification_level: str = "none"
    fully_verified: bool = False  # True only for levels "structure" and "decoded"
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

class WorkflowStage(str, Enum):
    UNDERSTAND_BRIEF = "1_understand_brief"
    RESEARCH_MEDIA = "2_research_media"
    COLLECT_ORGANIZE = "3_collect_organize"
    PREPARE_CAPCUT_PROJECT = "4_prepare_capcut_project"
    IMPORT_MEDIA = "5_import_media"
    DESKTOP_EDIT = "6_desktop_edit"
    PREVIEW_EVALUATE = "7_preview_evaluate"
    REFINE_CORRECTIONS = "8_refine_corrections"
    EXPORT_VERIFY = "9_export_verify"
    COMPLETED = "10_completed"

class OperationStatus(str, Enum):
    PENDING = "pending"
    EXECUTED_UNVERIFIED = "executed_unverified"
    VERIFIED = "verified"
    FAILED = "failed"
    RECOVERED = "recovered"

class EditOperation(BaseModel):
    operation_id: str
    stage: WorkflowStage
    action: str
    description: str
    status: OperationStatus = OperationStatus.PENDING
    evidence: str | None = None
    evidence_files: list[str] = Field(default_factory=list)
    error: str | None = None
    recovery_action: str | None = None
    # Set when a rollback to an earlier stage made this operation's evidence stale. The record is kept
    # for the audit trail, but it no longer counts as verification of the current project state.
    invalidated: bool = False
    invalidated_reason: str | None = None
    plan_item: str | None = None  # id of the edit-plan clip/audio/text item this operation carries out
    # Structured data for export operations (never parsed back out of `description`): where the export dialog was told
    # to write, resolved to an absolute path when the operation began. kind is "file" or "directory".
    expected_destination: str | None = None
    expected_destination_kind: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

class ExportProvenance(str, Enum):
    CAPCUT = "capcut_export"          # produced by CapCut during this project (operation + evidence + freshness)
    EXTERNAL = "external_import"      # supplied by the user / another tool; NOT claimed to come from CapCut

class ExportRecord(BaseModel):
    path: str
    provenance: ExportProvenance
    recorded_at: str = Field(default_factory=utc_now_iso)
    export_operation_id: str | None = None
    evidence_files: list[str] = Field(default_factory=list)
    file_size_bytes: int = 0
    file_mtime: str | None = None
    sha256: str | None = None
    verification_level: str = "none"
    structurally_valid: bool = False
    verified: bool = False  # structurally valid AND provenance requirements met
    problems: list[str] = Field(default_factory=list)
    note: str | None = None

class ProjectState(BaseModel):
    project_id: str
    project_name: str
    brief: str
    aspect_ratio: str = "9:16"
    target_resolution: str = "1080x1920"
    target_fps: int = 30
    target_duration_seconds: float | None = None
    reference_notes: list[str] = Field(default_factory=list)
    current_stage: WorkflowStage = WorkflowStage.UNDERSTAND_BRIEF
    completed_stages: list[WorkflowStage] = Field(default_factory=list)
    capcut_project_name: str | None = None
    export_path: str | None = None
    export_verified: bool = False
    export_record: ExportRecord | None = None
    # Editing intelligence gates (set require_edit_plan at project creation): an approved, valid edit plan is needed
    # before CapCut work starts, and a passing critique of the CURRENT export (same plan revision) before completion.
    require_edit_plan: bool = False
    last_critique: dict[str, Any] | None = None
    accepted_risks: list[str] = Field(default_factory=list)
    # Stage -> ISO time it was completed; rolled back together with completed_stages.
    stage_completed_at: dict[str, str] = Field(default_factory=dict)
    rollbacks: list[dict[str, Any]] = Field(default_factory=list)
    operations: list[EditOperation] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
