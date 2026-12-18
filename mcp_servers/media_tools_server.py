from __future__ import annotations
import logging, sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import AppConfig
from core.media_manager import MediaManager
from core.models import MediaType
from core.verification import validate_media_file
from mcp_servers.common import guarded
from mcp_servers.stdio_fallback import create_mcp_server

logging.basicConfig(stream=sys.stderr, level=logging.INFO)
_MGR: MediaManager | None = None

def _mgr() -> MediaManager:
    global _MGR
    if _MGR is None:
        _MGR = MediaManager(AppConfig.from_env(project_root=ROOT))
    return _MGR

mcp = create_mcp_server("media-tools", "Official-API stock footage, music, and SFX search, download, organization, and validation.")

@mcp.tool()
@guarded
def list_media_providers() -> dict[str, Any]:
    '''List media providers and whether their API key is configured.'''
    return {"ok": True, "providers": _mgr().list_providers()}

@mcp.tool()
@guarded
def search_videos(query: str, limit: int = 8, orientation: str | None = None, min_duration: float | None = None, max_duration: float | None = None, providers: list[str] | None = None, use_cache: bool = True) -> dict[str, Any]:
    '''Search Pexels/Pixabay for real stock video footage. orientation: landscape|portrait|square.'''
    return {"ok": True, **_mgr().search(query, MediaType.VIDEO, providers, limit, orientation, min_duration, max_duration, use_cache)}

@mcp.tool()
@guarded
def search_audio(query: str, audio_kind: str = "sfx", limit: int = 8, min_duration: float | None = None, max_duration: float | None = None, providers: list[str] | None = None, use_cache: bool = True) -> dict[str, Any]:
    '''Search Freesound (audio_kind=sfx) or Jamendo (audio_kind=music) for real audio assets.'''
    kind = audio_kind.strip().lower()
    if kind not in ("sfx", "music"):
        raise ValueError("audio_kind must be 'sfx' or 'music'.")
    return {"ok": True, **_mgr().search(query, MediaType.SFX if kind == "sfx" else MediaType.MUSIC, providers, limit, None, min_duration, max_duration, use_cache)}

@mcp.tool()
@guarded
def get_asset_info(provider: str, provider_id: str, media_type: str | None = None) -> dict[str, Any]:
    '''Get authoritative metadata and download link for one asset from the provider's API.
    media_type (video|music|sfx) matters for Freesound, which serves both music and SFX: it is preserved in the result.'''
    mt = MediaType(media_type.strip().lower()) if media_type else None
    return {"ok": True, "asset": _mgr().get_asset_info(provider, provider_id, mt).model_dump(mode="json")}

@mcp.tool()
@guarded
def download_asset(project_id: str, provider: str, provider_id: str, media_type: str = "video", filename_prefix: str | None = None,
                   title: str | None = None, source_url: str | None = None, download_url: str | None = None,
                   file_extension: str | None = None, author: str | None = None, license_name: str | None = None) -> dict[str, Any]:
    '''Download, deduplicate, organize and validate an asset found via search_videos/search_audio.

    The asset is re-resolved from the provider's own API using provider + provider_id. The optional
    title/source_url/download_url/file_extension/author/license_name arguments are accepted for
    compatibility but IGNORED: download URLs typed by an agent are never trusted.
    '''
    return {"ok": True, **_mgr().download_by_id(project_id, provider, provider_id, MediaType(media_type.strip().lower()), filename_prefix)}

@mcp.tool()
@guarded
def list_workspace_assets(project_id: str) -> dict[str, Any]:
    '''List downloaded assets and metadata for a project.'''
    return {"ok": True, **_mgr().list_project_assets(project_id)}

@mcp.tool()
@guarded
def verify_media_file(file_path: str) -> dict[str, Any]:
    '''Validate a local media file and report how much was verified: `verification_level` is none | header (signature+size only) |
    structure (ffprobe parsed the container) | decoded (ffmpeg decoded everything). Only structure/decoded are `fully_verified`.'''
    cfg = _mgr().config
    res = validate_media_file(file_path, cfg.ffprobe_path, ffmpeg_path=cfg.ffmpeg_path)
    return {"ok": res.valid, "fully_verified": res.fully_verified, "validation": res.model_dump(mode="json")}

if __name__ == "__main__":
    mcp.run(transport="stdio")
