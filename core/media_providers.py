from __future__ import annotations
import re
from abc import ABC, abstractmethod
from typing import Any
import requests
from core.errors import ProviderAuthError, ProviderError, ProviderRateLimitError
from core.models import MediaAsset, MediaType

class MediaProvider(ABC):
    name: str = ""
    supported_types: tuple[MediaType, ...] = ()

    def __init__(self, api_key: str | None, timeout_seconds: int = 30, session: requests.Session | None = None) -> None:
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "AI-Video-Editor/0.1")

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _require_key(self) -> str:
        if not self.api_key:
            raise ProviderAuthError(self.name, f"Missing API key for '{self.name}'. Configure it in .env.")
        return self.api_key

    _SECRET_QUERY_RE = re.compile(r"((?:[?&]|\b)(?:key|client_id|token|api_key)=)[^&\s'\"]+", re.I)

    def _redact(self, text: str) -> str:
        '''Remove the API key (and key-like query params) from text shown to the agent.

        requests embeds the full URL in exception messages; Pixabay and Jamendo put
        their credential in the query string, so it would otherwise leak into tool output.
        '''
        out = str(text)
        if self.api_key:
            out = out.replace(self.api_key, "***")
        return self._SECRET_QUERY_RE.sub(r"\1***", out)

    def _get_json(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        try:
            resp = self.session.get(url, params=params, headers=headers, timeout=self.timeout_seconds)
        except requests.RequestException as exc:
            raise ProviderError(self.name, f"Request failed: {self._redact(str(exc))}") from None
        if resp.status_code in (401, 403):
            raise ProviderAuthError(self.name, "API key rejected.", status_code=resp.status_code)
        if resp.status_code == 429:
            msg = "Cloudflare/anti-bot 429 challenge." if "cloudflare" in (resp.text or "").lower() else "Rate limit exceeded."
            raise ProviderRateLimitError(self.name, msg, status_code=429)
        if resp.status_code >= 400:
            raise ProviderError(self.name, self._redact((resp.text or "")[:200]), status_code=resp.status_code)
        if "html" in resp.headers.get("Content-Type", "").lower():
            raise ProviderRateLimitError(self.name, "Unexpected HTML response (possible anti-bot block).", status_code=resp.status_code)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(self.name, f"Invalid JSON: {self._redact(str(exc))}", status_code=resp.status_code) from None
        if not isinstance(data, dict):
            raise ProviderError(self.name, "Expected JSON object.")
        return data

    @abstractmethod
    def search(self, query: str, media_type: MediaType, limit: int = 10, orientation: str | None = None,
               min_duration: float | None = None, max_duration: float | None = None) -> list[MediaAsset]: ...

    @abstractmethod
    def get_asset(self, provider_id: str, media_type: MediaType | None = None) -> MediaAsset: ...


class PexelsVideoProvider(MediaProvider):
    name = "pexels"
    supported_types = (MediaType.VIDEO,)
    BASE_URL = "https://api.pexels.com/v1/videos"

    @staticmethod
    def _best_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
        mp4s = [f for f in files if f.get("link") and "mp4" in str(f.get("file_type", "")).lower()]
        cands = mp4s or [f for f in files if f.get("link")]
        if not cands:
            return None
        return max(cands, key=lambda x: (1 if x.get("quality") == "hd" else 0, int(x.get("width") or 0) * int(x.get("height") or 0)))

    def _norm(self, item: dict[str, Any]) -> MediaAsset | None:
        best = self._best_file(item.get("video_files") or [])
        if not best:
            return None
        vid = str(item.get("id"))
        url = str(item.get("url") or f"https://www.pexels.com/video/{vid}/")
        title = url.rstrip("/").split("/")[-1].replace("-", " ").strip() or f"Pexels Video {vid}"
        return MediaAsset(
            provider=self.name, provider_id=vid, media_type=MediaType.VIDEO, title=title,
            source_url=url, download_url=str(best["link"]), file_extension=".mp4",
            duration_seconds=float(item["duration"]) if item.get("duration") is not None else None,
            width=int(best["width"]) if best.get("width") else item.get("width"),
            height=int(best["height"]) if best.get("height") else item.get("height"),
            author=(item.get("user") or {}).get("name"), license="Pexels License",
        )

    def search(self, query: str, media_type: MediaType = MediaType.VIDEO, limit: int = 10,
               orientation: str | None = None, min_duration: float | None = None, max_duration: float | None = None) -> list[MediaAsset]:
        if media_type != MediaType.VIDEO:
            raise ProviderError(self.name, f"Unsupported media type: {media_type.value}")
        key = self._require_key()
        params: dict[str, Any] = {"query": query, "per_page": max(1, min(int(limit), 80))}
        if orientation in ("landscape", "portrait", "square"):
            params["orientation"] = orientation
        if min_duration is not None:
            params["min_duration"] = int(min_duration)
        if max_duration is not None:
            params["max_duration"] = int(max_duration)
        data = self._get_json(f"{self.BASE_URL}/search", params=params, headers={"Authorization": key})
        return [a for raw in (data.get("videos") or []) if (a := self._norm(raw)) is not None][:limit]

    def get_asset(self, provider_id: str, media_type: MediaType | None = None) -> MediaAsset:
        key = self._require_key()
        asset = self._norm(self._get_json(f"{self.BASE_URL}/videos/{provider_id}", headers={"Authorization": key}))
        if not asset:
            raise ProviderError(self.name, f"Video {provider_id} has no downloadable stream.")
        return asset


class PixabayVideoProvider(MediaProvider):
    name = "pixabay"
    supported_types = (MediaType.VIDEO,)
    BASE_URL = "https://pixabay.com/api/videos/"

    def _norm(self, hit: dict[str, Any]) -> MediaAsset | None:
        vids = hit.get("videos") or {}
        variant = next((vids[t] for t in ("large", "medium", "small", "tiny") if isinstance(vids.get(t), dict) and vids[t].get("url")), None)
        if not variant:
            return None
        vid = str(hit.get("id"))
        tags = [t.strip() for t in str(hit.get("tags", "")).split(",") if t.strip()]
        return MediaAsset(
            provider=self.name, provider_id=vid, media_type=MediaType.VIDEO,
            title=", ".join(tags[:4]) or f"Pixabay Video {vid}",
            source_url=str(hit.get("pageURL") or f"https://pixabay.com/videos/id-{vid}/"),
            download_url=str(variant["url"]), file_extension=".mp4",
            duration_seconds=float(hit["duration"]) if hit.get("duration") is not None else None,
            width=int(variant["width"]) if variant.get("width") else None,
            height=int(variant["height"]) if variant.get("height") else None,
            author=hit.get("user"), license="Pixabay Content License", tags=tags,
        )

    def search(self, query: str, media_type: MediaType = MediaType.VIDEO, limit: int = 10,
               orientation: str | None = None, min_duration: float | None = None, max_duration: float | None = None) -> list[MediaAsset]:
        if media_type != MediaType.VIDEO:
            raise ProviderError(self.name, f"Unsupported media type: {media_type.value}")
        key = self._require_key()
        data = self._get_json(self.BASE_URL, params={"key": key, "q": query, "per_page": max(3, min(int(limit), 200)), "safesearch": "true"})
        out: list[MediaAsset] = []
        for hit in data.get("hits") or []:
            a = self._norm(hit)
            if not a:
                continue
            if min_duration is not None and (a.duration_seconds or 0) < min_duration:
                continue
            if max_duration is not None and (a.duration_seconds or 1e9) > max_duration:
                continue
            if orientation == "portrait" and a.width and a.height and a.width > a.height:
                continue
            if orientation == "landscape" and a.width and a.height and a.height > a.width:
                continue
            out.append(a)
            if len(out) >= limit:
                break
        return out

    def get_asset(self, provider_id: str, media_type: MediaType | None = None) -> MediaAsset:
        key = self._require_key()
        hits = (self._get_json(self.BASE_URL, params={"key": key, "id": provider_id})).get("hits") or []
        asset = self._norm(hits[0]) if hits else None
        if not asset:
            raise ProviderError(self.name, f"Video {provider_id} not found.")
        return asset


class FreesoundProvider(MediaProvider):
    name = "freesound"
    supported_types = (MediaType.SFX, MediaType.MUSIC)
    BASE_URL = "https://freesound.org/apiv2"
    FIELDS = "id,name,duration,username,license,url,previews,tags"

    def _norm(self, item: dict[str, Any], media_type: MediaType) -> MediaAsset | None:
        previews = item.get("previews") or {}
        dl = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or previews.get("preview-hq-ogg")
        if not dl:
            return None
        sid = str(item.get("id"))
        return MediaAsset(
            provider=self.name, provider_id=sid, media_type=media_type,
            title=str(item.get("name") or f"Freesound {sid}"),
            source_url=str(item.get("url") or f"https://freesound.org/s/{sid}/"),
            download_url=str(dl), file_extension=".ogg" if str(dl).lower().endswith(".ogg") else ".mp3",
            duration_seconds=float(item["duration"]) if item.get("duration") is not None else None,
            author=item.get("username"), license=item.get("license"), tags=list(item.get("tags") or []),
        )

    def search(self, query: str, media_type: MediaType = MediaType.SFX, limit: int = 10,
               orientation: str | None = None, min_duration: float | None = None, max_duration: float | None = None) -> list[MediaAsset]:
        if media_type not in self.supported_types:
            raise ProviderError(self.name, f"Unsupported media type: {media_type.value}")
        key = self._require_key()
        params: dict[str, Any] = {"query": query, "fields": self.FIELDS, "page_size": max(1, min(int(limit), 150))}
        if min_duration is not None or max_duration is not None:
            params["filter"] = f"duration:[{min_duration or 0} TO {max_duration if max_duration is not None else '*'}]"
        data = self._get_json(f"{self.BASE_URL}/search/text/", params=params, headers={"Authorization": f"Token {key}"})
        return [a for r in (data.get("results") or []) if (a := self._norm(r, media_type)) is not None][:limit]

    def get_asset(self, provider_id: str, media_type: MediaType | None = None) -> MediaAsset:
        '''Freesound serves both music and SFX from one endpoint, so the requested type must be passed in
        and is preserved (default SFX only when the caller does not say).'''
        wanted = media_type or MediaType.SFX
        if wanted not in self.supported_types:
            raise ProviderError(self.name, f"Unsupported media type: {wanted.value}")
        key = self._require_key()
        data = self._get_json(f"{self.BASE_URL}/sounds/{provider_id}/", params={"fields": self.FIELDS}, headers={"Authorization": f"Token {key}"})
        asset = self._norm(data, wanted)
        if not asset:
            raise ProviderError(self.name, f"Sound {provider_id} has no preview URL.")
        return asset


class JamendoProvider(MediaProvider):
    name = "jamendo"
    supported_types = (MediaType.MUSIC,)
    BASE_URL = "https://api.jamendo.com/v3.0/tracks/"

    def _norm(self, item: dict[str, Any]) -> MediaAsset | None:
        if item.get("audiodownload_allowed") is False:
            return None
        dl = item.get("audiodownload") or item.get("audio")
        if not dl:
            return None
        tid = str(item.get("id"))
        return MediaAsset(
            provider=self.name, provider_id=tid, media_type=MediaType.MUSIC,
            title=str(item.get("name") or f"Jamendo Track {tid}"),
            source_url=str(item.get("shareurl") or f"https://www.jamendo.com/track/{tid}"),
            download_url=str(dl), file_extension=".mp3",
            duration_seconds=float(item["duration"]) if item.get("duration") is not None else None,
            author=item.get("artist_name"), license=str(item.get("license_ccurl") or "Creative Commons"),
        )

    def search(self, query: str, media_type: MediaType = MediaType.MUSIC, limit: int = 10,
               orientation: str | None = None, min_duration: float | None = None, max_duration: float | None = None) -> list[MediaAsset]:
        if media_type != MediaType.MUSIC:
            raise ProviderError(self.name, f"Unsupported media type: {media_type.value}")
        cid = self._require_key()
        data = self._get_json(self.BASE_URL, params={"client_id": cid, "format": "json", "search": query, "limit": max(1, min(limit * 2, 100)), "audioformat": "mp32", "audiodlformat": "mp32"})
        out: list[MediaAsset] = []
        for item in data.get("results") or []:
            a = self._norm(item)
            if not a:
                continue
            if min_duration is not None and (a.duration_seconds or 0) < min_duration:
                continue
            if max_duration is not None and (a.duration_seconds or 1e9) > max_duration:
                continue
            out.append(a)
            if len(out) >= limit:
                break
        return out

    def get_asset(self, provider_id: str, media_type: MediaType | None = None) -> MediaAsset:
        cid = self._require_key()
        results = (self._get_json(self.BASE_URL, params={"client_id": cid, "format": "json", "id": provider_id, "audioformat": "mp32", "audiodlformat": "mp32"})).get("results") or []
        asset = self._norm(results[0]) if results else None
        if not asset:
            raise ProviderError(self.name, f"Track {provider_id} unavailable or not downloadable.")
        return asset
