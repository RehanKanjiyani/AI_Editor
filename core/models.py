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
    verified: bool = False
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
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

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
    operations: list[EditOperation] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
