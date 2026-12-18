from __future__ import annotations
import hashlib, json, re, shutil, sqlite3, time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse
import requests
from core.config import AppConfig
from core.errors import ConfigurationError, MediaDownloadError, ProviderError
from core.paths import project_path
from core.media_providers import FreesoundProvider, JamendoProvider, MediaProvider, PexelsVideoProvider, PixabayVideoProvider
from core.models import DownloadedAssetRecord, MediaAsset, MediaType, utc_now_iso
from core.verification import validate_media_file

class MediaCacheStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS search_cache (cache_key TEXT PRIMARY KEY, provider TEXT, created_at REAL, payload_json TEXT);
                CREATE TABLE IF NOT EXISTS downloaded_assets (canonical_key TEXT PRIMARY KEY, sha256 TEXT, local_path TEXT, record_json TEXT, downloaded_at TEXT);
                CREATE INDEX IF NOT EXISTS idx_sha ON downloaded_assets (sha256);
            ''')

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        # sqlite3's own context manager only commits; it never closes. An unclosed
        # connection keeps the database file locked on Windows.
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    @staticmethod
    def key(provider: str, endpoint: str, params: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps({"p": provider.lower(), "e": endpoint, "q": params}, sort_keys=True).encode()).hexdigest()

    def get_search(self, k: str, ttl: int) -> dict[str, Any] | None:
        with self._conn() as c:
            r = c.execute("SELECT created_at, payload_json FROM search_cache WHERE cache_key=?", (k,)).fetchone()
        return json.loads(r["payload_json"]) if r and (time.time() - float(r["created_at"])) <= ttl else None

    def set_search(self, k: str, provider: str, payload: dict[str, Any]) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO search_cache VALUES (?,?,?,?)", (k, provider.lower(), time.time(), json.dumps(payload)))

    def by_key(self, ck: str) -> DownloadedAssetRecord | None:
        with self._conn() as c:
            r = c.execute("SELECT record_json FROM downloaded_assets WHERE canonical_key=?", (ck,)).fetchone()
        return DownloadedAssetRecord.model_validate_json(r["record_json"]) if r else None

    def by_sha(self, sha: str) -> DownloadedAssetRecord | None:
        with self._conn() as c:
            r = c.execute("SELECT record_json FROM downloaded_assets WHERE sha256=? LIMIT 1", (sha,)).fetchone()
        return DownloadedAssetRecord.model_validate_json(r["record_json"]) if r else None

    def upsert(self, rec: DownloadedAssetRecord) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO downloaded_assets VALUES (?,?,?,?,?)", (rec.canonical_key, rec.sha256, rec.local_path, rec.model_dump_json(), rec.downloaded_at))

class MediaManager:
    SUBDIRS = {MediaType.VIDEO: "footage", MediaType.MUSIC: "music", MediaType.SFX: "sfx", MediaType.IMAGE: "other", MediaType.OTHER: "other"}

    def __init__(self, config: AppConfig, providers: dict[str, MediaProvider] | None = None, session: requests.Session | None = None) -> None:
        self.config = config
        self.config.ensure_directories()
        self.cache = MediaCacheStore(self.config.cache_dir / "media_cache.sqlite3")
        self.session = session or requests.Session()
        self.providers = providers if providers is not None else {
            "pexels": PexelsVideoProvider(config.pexels_api_key, config.http_timeout_seconds, self.session),
            "pixabay": PixabayVideoProvider(config.pixabay_api_key, config.http_timeout_seconds, self.session),
            "freesound": FreesoundProvider(config.freesound_api_key, config.http_timeout_seconds, self.session),
            "jamendo": JamendoProvider(config.jamendo_client_id, config.http_timeout_seconds, self.session),
        }

    def list_providers(self) -> list[dict[str, Any]]:
        return [{"name": n, "configured": p.is_configured, "supported_types": [t.value for t in p.supported_types]} for n, p in self.providers.items()]

    def _pick(self, mtype: MediaType, names: list[str] | None) -> list[MediaProvider]:
        if names:
            out = []
            for raw in names:
                k = raw.strip().lower()
                if k not in self.providers or mtype not in self.providers[k].supported_types:
                    raise ConfigurationError(f"Provider '{raw}' unavailable for '{mtype.value}'.")
                out.append(self.providers[k])
            return out
        configured = [p for p in self.providers.values() if mtype in p.supported_types and p.is_configured]
        if not configured:
            raise ConfigurationError(f"No configured API provider for '{mtype.value}'. Add key to .env.")
        return configured

    def search(self, query: str, media_type: MediaType, providers: list[str] | None = None, limit: int = 8,
               orientation: str | None = None, min_duration: float | None = None, max_duration: float | None = None, use_cache: bool = True) -> dict[str, Any]:
        if not query.strip():
            raise ValueError("Search query cannot be empty.")
        selected = self._pick(media_type, providers)
        results: list[MediaAsset] = []
        errors: dict[str, str] = {}
        hits: list[str] = []
        for prov in selected:
            ck = self.cache.key(prov.name, media_type.value, {"q": query.strip().lower(), "l": limit, "o": orientation, "min": min_duration, "max": max_duration})
            cached = self.cache.get_search(ck, self.config.search_cache_ttl_seconds) if use_cache else None
            if cached is not None:
                hits.append(prov.name)
                results.extend(MediaAsset.model_validate(x) for x in cached.get("items", []))
                continue
            try:
                found = prov.search(query.strip(), media_type, limit, orientation, min_duration, max_duration)
                self.cache.set_search(ck, prov.name, {"items": [a.model_dump(mode="json") for a in found]})
                results.extend(found)
            except ProviderError as exc:
                errors[prov.name] = str(exc)
        if not results and len(errors) == len(selected):
            raise ProviderError("media_search", "; ".join(f"{k}: {v}" for k, v in errors.items()))
        return {"query": query.strip(), "media_type": media_type.value, "count": len(results), "cache_hits": hits, "provider_errors": errors, "assets": [a.model_dump(mode="json") for a in results]}

    def get_asset_info(self, provider: str, provider_id: str, media_type: MediaType | None = None) -> MediaAsset:
        k = provider.strip().lower()
        if k not in self.providers:
            raise ConfigurationError(f"Unknown provider: {provider}")
        if media_type is not None and media_type not in self.providers[k].supported_types:
            raise ConfigurationError(f"Provider '{provider}' does not offer '{media_type.value}'.")
        return self.providers[k].get_asset(str(provider_id), media_type)

    def download_by_id(self, project_id: str, provider: str, provider_id: str, media_type: MediaType,
                       filename_prefix: str | None = None) -> dict[str, Any]:
        '''Download an asset resolved from the provider's own API.

        Title, URLs, licence and author come from the provider response, never from the caller,
        so an agent cannot download a made-up URL by passing it in.
        '''
        k = provider.strip().lower()
        if k not in self.providers:
            raise ConfigurationError(f"Unknown provider: {provider}")
        if media_type not in self.providers[k].supported_types:
            raise ConfigurationError(f"Provider '{provider}' does not offer '{media_type.value}'.")
        asset = self.providers[k].get_asset(str(provider_id), media_type).model_copy(update={"media_type": media_type})
        result = self.download_asset(asset, project_id, filename_prefix)
        result["resolved_from"] = "provider_api"
        return result

    @staticmethod
    def _verification_fields(val: Any) -> dict[str, Any]:
        '''Manifest fields describing how much was verified. `verified` stays True only for a parsed container
        (structure/decoded); a header-only check is recorded as such and is NOT called verified.'''
        return {"verified": bool(val.fully_verified), "fully_verified": bool(val.fully_verified),
                "verification_level": val.verification_level, "verification_details": val.model_dump(mode="json")}

    @staticmethod
    def _sha256_file(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()

    def _save_manifest(self, project_id: str, rec: DownloadedAssetRecord) -> None:
        mf = project_path(self.config.projects_dir, project_id) / "assets_manifest.json"
        mf.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {"project_id": project_id, "assets": []}
        data["assets"] = [a for a in data.get("assets", []) if a.get("canonical_key") != rec.canonical_key] + [rec.model_dump(mode="json")]
        data["updated_at"] = utc_now_iso()
        mf.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def download_asset(self, asset: MediaAsset, project_id: str, filename_prefix: str | None = None) -> dict[str, Any]:
        scheme = urlparse(asset.download_url).scheme.lower()
        if scheme not in ("http", "https"):
            raise MediaDownloadError(f"Refusing download_url with scheme {scheme!r}; only http(s) is allowed.")
        target_dir = project_path(self.config.projects_dir, project_id) / "assets" / self.SUBDIRS.get(asset.media_type, "other")
        target_dir.mkdir(parents=True, exist_ok=True)
        slug = (re.sub(r"[^a-zA-Z0-9]+", "_", (filename_prefix or asset.title).lower()).strip("_") or "asset")[:48]
        ext = asset.file_extension if asset.file_extension.startswith(".") else f".{asset.file_extension}"
        dest = target_dir / f"{asset.provider}_{asset.provider_id}_{slug}{ext}"

        existing = self.cache.by_key(asset.record_key)
        if existing and Path(existing.local_path).is_file():
            if Path(existing.local_path).resolve() != dest.resolve():
                shutil.copy2(existing.local_path, dest)
            val = validate_media_file(dest, self.config.ffprobe_path, ffmpeg_path=self.config.ffmpeg_path)
            if val.valid:
                rec = existing.model_copy(update={"local_path": str(dest.resolve()), "media_type": asset.media_type,
                                                  **self._verification_fields(val)})
                self._save_manifest(project_id, rec)
                return {"status": "deduplicated_by_key", "downloaded": False, "record": rec.model_dump(mode="json"), "validation": val.model_dump(mode="json")}

        tmp = target_dir / f".{dest.name}.part"
        max_bytes = self.config.max_download_mb * 1024 * 1024
        try:
            with self.session.get(asset.download_url, stream=True, timeout=self.config.http_timeout_seconds) as resp:
                if resp.status_code >= 400:
                    raise MediaDownloadError(f"Download HTTP {resp.status_code} for {asset.canonical_key}")
                written = 0
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > max_bytes:
                            raise MediaDownloadError(
                                f"Download exceeds AIVE_MAX_DOWNLOAD_MB={self.config.max_download_mb}; aborted.")
                        fh.write(chunk)
        except requests.RequestException as exc:
            tmp.unlink(missing_ok=True)
            raise MediaDownloadError(f"Network error: {exc}") from None
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

        val = validate_media_file(tmp, self.config.ffprobe_path, ffmpeg_path=self.config.ffmpeg_path)
        if not val.valid:
            tmp.unlink(missing_ok=True)
            raise MediaDownloadError(f"Invalid media downloaded: {'; '.join(val.errors)}")

        sha = self._sha256_file(tmp)
        size = tmp.stat().st_size
        dup = self.cache.by_sha(sha)
        status = "downloaded"
        if dup and Path(dup.local_path).is_file():
            tmp.unlink(missing_ok=True)
            if Path(dup.local_path).resolve() != dest.resolve():
                shutil.copy2(dup.local_path, dest)
            status = "deduplicated_by_sha256"
        else:
            tmp.replace(dest)

        rec = DownloadedAssetRecord(
            canonical_key=asset.record_key, provider=asset.provider, provider_id=asset.provider_id,
            media_type=asset.media_type, title=asset.title, source_url=asset.source_url, download_url=asset.download_url,
            local_path=str(dest.resolve()), sha256=sha, file_size_bytes=size, license=asset.license, author=asset.author,
            duration_seconds=val.duration_seconds or asset.duration_seconds, width=val.width or asset.width,
            height=val.height or asset.height, **self._verification_fields(val),
        )
        self.cache.upsert(rec)
        self._save_manifest(project_id, rec)
        return {"status": status, "downloaded": status == "downloaded", "record": rec.model_dump(mode="json"), "validation": val.model_dump(mode="json")}

    def list_project_assets(self, project_id: str) -> dict[str, Any]:
        mf = project_path(self.config.projects_dir, project_id) / "assets_manifest.json"
        if not mf.is_file():
            return {"project_id": project_id, "count": 0, "assets": [], "fully_verified_count": 0, "partially_verified": []}
        data = json.loads(mf.read_text(encoding="utf-8"))
        assets = data.get("assets", [])
        partial = [a.get("local_path") for a in assets if not a.get("fully_verified")]
        return {"project_id": project_id, "count": len(assets), "assets": assets,
                "fully_verified_count": len(assets) - len(partial), "partially_verified": partial}
