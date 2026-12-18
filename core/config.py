from __future__ import annotations
import os, shutil
from dataclasses import dataclass
from pathlib import Path

def _parse_dotenv(env_path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not env_path.is_file():
        return vals
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if " #" in v and not v.startswith(("'", '"')):
            v = v.split(" #", 1)[0].strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            vals[k] = v
    return vals

def load_env(project_root: Path | None = None) -> None:
    root = project_root or Path(__file__).resolve().parent.parent
    env_file = root / ".env"
    if not env_file.is_file():
        return
    try:
        from dotenv import load_dotenv  # type: ignore
        load_dotenv(dotenv_path=env_file, override=False)
    except ImportError:
        for k, v in _parse_dotenv(env_file).items():
            os.environ.setdefault(k, v)

@dataclass(frozen=True)
class AppConfig:
    project_root: Path
    workspace_dir: Path
    cache_dir: Path
    projects_dir: Path
    ffprobe_path: str | None
    ffmpeg_path: str | None
    pexels_api_key: str | None
    pixabay_api_key: str | None
    freesound_api_key: str | None
    jamendo_client_id: str | None
    search_cache_ttl_seconds: int
    http_timeout_seconds: int
    max_download_mb: int = 1024

    @classmethod
    def from_env(
        cls,
        project_root: Path | None = None,
        workspace_override: Path | None = None,
        load_dotenv_file: bool = True,
    ) -> "AppConfig":
        root = (project_root or Path(__file__).resolve().parent.parent).resolve()
        if load_dotenv_file:
            load_env(root)
        env_ws = os.environ.get("AIVE_WORKSPACE_DIR", "").strip()
        ws = (
            Path(workspace_override).resolve()
            if workspace_override
            else (Path(env_ws).expanduser().resolve() if env_ws else (root / "workspace").resolve())
        )
        opt = lambda name: os.environ.get(name, "").strip() or None

        def _int(name: str, default: int) -> int:
            try:
                v = int(os.environ.get(name, "").strip())
                return v if v > 0 else default
            except ValueError:
                return default

        return cls(
            project_root=root,
            workspace_dir=ws,
            cache_dir=ws / "cache",
            projects_dir=ws / "projects",
            ffprobe_path=opt("FFPROBE_PATH") or shutil.which("ffprobe"),
            ffmpeg_path=opt("FFMPEG_PATH") or shutil.which("ffmpeg"),
            pexels_api_key=opt("PEXELS_API_KEY"),
            pixabay_api_key=opt("PIXABAY_API_KEY"),
            freesound_api_key=opt("FREESOUND_API_KEY"),
            jamendo_client_id=opt("JAMENDO_CLIENT_ID"),
            search_cache_ttl_seconds=_int("AIVE_SEARCH_CACHE_TTL_SECONDS", 86400),
            http_timeout_seconds=_int("AIVE_HTTP_TIMEOUT_SECONDS", 30),
            max_download_mb=_int("AIVE_MAX_DOWNLOAD_MB", 1024),
        )

    def ensure_directories(self) -> None:
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
