from __future__ import annotations
import json, subprocess, time, wave
from pathlib import Path
from typing import Any
from PIL import Image, ImageChops
from core.models import MediaValidationResult

HEADER_BYTES = 64
VERIFICATION_LEVELS = ("none", "header", "structure", "decoded")
FULL_LEVELS = frozenset({"structure", "decoded"})


def is_fully_verified(level: str | None) -> bool:
    '''Only a parsed container (or a full decode) counts. A matching file signature does not.'''
    return level in FULL_LEVELS


def _read_header(p: Path, n: int = HEADER_BYTES) -> bytes:
    with p.open("rb") as fh:
        return fh.read(n)


def _detect_container(header: bytes) -> str | None:
    if len(header) < 4:
        return None
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return "mp4/mov"
    if header.startswith(b"RIFF") and len(header) >= 12 and header[8:12] == b"WAVE":
        return "wav"
    if header.startswith(b"ID3") or (header[0] == 0xFF and (header[1] & 0xE0) == 0xE0):
        return "mp3"
    if header.startswith(b"OggS"):
        return "ogg"
    if header.startswith(b"fLaC"):
        return "flac"
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        return "mkv/webm"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if header[:64].lstrip().lower().startswith((b"<!doctype html", b"<html", b"<?xml")):
        return "html/xml_error"
    return None


def validate_media_file(path: str | Path, ffprobe_path: str | None = None, min_size_bytes: int = 128,
                        ffmpeg_path: str | None = None) -> MediaValidationResult:
    '''Validate a media file and report HOW MUCH was verified (`verification_level`).

    * Without ffprobe the result is "header" (signature + size only): a file that merely *starts* like an
      MP4 passes. It is `valid` (not rejected) but NOT `fully_verified`.
    * With ffprobe the container is parsed -> "structure". A WAV parsed by the stdlib is also "structure".
    * With ffmpeg_path as well, the whole file is decoded -> "decoded".
    '''
    p = Path(path)
    if not p.is_file():
        return MediaValidationResult(path=str(p), exists=False, valid=False, errors=[f"File not found: {p}"])
    size = p.stat().st_size
    errors: list[str] = []
    warnings: list[str] = []
    if size < min_size_bytes:
        errors.append(f"File size {size}B below minimum {min_size_bytes}B.")
    header = _read_header(p)
    container = _detect_container(header)
    if container == "html/xml_error":
        errors.append("File is an HTML/XML error page, not binary media.")
    elif container is None:
        errors.append("Unrecognized media container signature.")

    duration = width = height = video_codec = audio_codec = None
    has_video = container in ("mp4/mov", "mkv/webm")
    has_audio = container in ("wav", "mp3", "ogg", "flac")
    used_ffprobe = False

    if container == "wav" and not errors:
        try:
            with wave.open(str(p), "rb") as wf:
                duration = round(wf.getnframes() / float(wf.getframerate()), 3) if wf.getframerate() > 0 else None
                audio_codec = "pcm"
        except (wave.Error, EOFError) as exc:
            errors.append(f"Corrupt WAV: {exc}")

    if ffprobe_path and not errors:
        try:
            proc = subprocess.run(
                [ffprobe_path, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or f"ffprobe exit {proc.returncode}")
            probe = json.loads(proc.stdout)
            used_ffprobe = True
            fmt = probe.get("format") or {}
            if fmt.get("duration") is not None:
                duration = round(float(fmt["duration"]), 3)
            has_video = has_audio = False
            for s in probe.get("streams") or []:
                if s.get("codec_type") == "video" and not has_video:
                    has_video, video_codec = True, s.get("codec_name")
                    width = int(s["width"]) if s.get("width") else width
                    height = int(s["height"]) if s.get("height") else height
                elif s.get("codec_type") == "audio" and not has_audio:
                    has_audio, audio_codec = True, s.get("codec_name")
            if not has_video and not has_audio:
                errors.append("ffprobe found no audio or video streams.")
        except Exception as exc:  # includes OSError (bad ffprobe path) and TimeoutExpired
            errors.append(f"ffprobe failed: {exc}")
    elif not ffprobe_path and container in ("mp4/mov", "mkv/webm", "mp3", "ogg", "flac"):
        warnings.append("ffprobe not available: only the file header and size were checked, not the stream structure.")

    valid = len(errors) == 0
    level = "none"
    if valid:
        parsed_wav = container == "wav" and audio_codec == "pcm"
        level = "structure" if (used_ffprobe or parsed_wav) else "header"
        if level == "structure" and ffmpeg_path and used_ffprobe:
            ok, msg = decode_check(p, ffmpeg_path)
            if ok:
                level = "decoded"
            else:
                errors.append(f"Full decode check failed: {msg}")
                valid, level = False, "none"
        if level == "header" and not any("header" in w for w in warnings):
            warnings.append("Only the file signature and size were checked (header level), not the stream structure.")
    return MediaValidationResult(
        path=str(p), exists=True, valid=valid, file_size_bytes=size,
        detected_container=container, duration_seconds=duration, width=width, height=height,
        video_codec=video_codec, audio_codec=audio_codec, has_video=has_video,
        has_audio=has_audio, used_ffprobe=used_ffprobe, errors=errors, warnings=warnings,
        verification_level=level, fully_verified=is_fully_verified(level) and valid,
    )


def wait_until_stable(path: str | Path, stable_seconds: float = 1.0, interval: float = 0.25, timeout: float = 30.0) -> bool:
    '''True once the file's size has not changed for `stable_seconds` (export finished writing).'''
    p = Path(path)
    if stable_seconds <= 0:
        return p.is_file()
    deadline = time.monotonic() + timeout
    last = -1
    stable_since: float | None = None
    while time.monotonic() < deadline:
        if not p.is_file():
            return False
        size = p.stat().st_size
        now = time.monotonic()
        if size == last and size > 0:
            stable_since = stable_since if stable_since is not None else now
            if now - stable_since >= stable_seconds:
                return True
        else:
            stable_since = None
            last = size
        time.sleep(interval)
    return False


def decode_check(path: str | Path, ffmpeg_path: str, timeout: float = 300.0) -> tuple[bool, str]:
    '''Decode the whole file with FFmpeg (output discarded) to detect truncation/corruption.

    This is a validation step only; FFmpeg never produces or edits any deliverable.
    '''
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"decode check could not run: {exc}"
    msg = (proc.stderr or "").strip()
    if proc.returncode != 0 or msg:
        return False, msg[:500] or f"ffmpeg exit {proc.returncode}"
    return True, ""


def verify_export_video(
    export_path: str | Path, ffprobe_path: str | None = None,
    min_duration_seconds: float | None = None, max_duration_seconds: float | None = None,
    require_audio: bool = False, expected_width: int | None = None, expected_height: int | None = None,
    ffmpeg_path: str | None = None, stable_seconds: float = 1.0,
) -> MediaValidationResult:
    '''Verify a CapCut export. Stricter than validate_media_file:

    * ffprobe is REQUIRED. A header sniff alone is not evidence that an export is a real video.
    * the file size must be stable (CapCut has finished writing it);
    * resolution must match exactly when expected_* are given;
    * if ffmpeg is available the whole file is decoded to catch truncation.
    '''
    p = Path(export_path)
    if not p.is_file():
        return validate_media_file(p, ffprobe_path=ffprobe_path, min_size_bytes=1024)
    if not wait_until_stable(p, stable_seconds=stable_seconds):
        res = validate_media_file(p, ffprobe_path=ffprobe_path, min_size_bytes=1024)
        res.errors.append("File size is still changing (export may still be writing) or file vanished.")
        res.valid = False
        return res
    res = validate_media_file(p, ffprobe_path=ffprobe_path, min_size_bytes=1024)
    if res.detected_container not in ("mp4/mov", "mkv/webm"):
        res.errors.append(f"Unsupported video container: {res.detected_container}")
    if not res.used_ffprobe:
        res.errors.append("ffprobe is required to verify an export (set FFPROBE_PATH or add it to PATH); "
                          "stream, duration and resolution could not be confirmed.")
    else:
        if not res.has_video:
            res.errors.append("No video stream found.")
        if not res.duration_seconds or res.duration_seconds <= 0:
            res.errors.append("Export has no positive duration.")
        if require_audio and not res.has_audio:
            res.errors.append("Required audio stream missing.")
        if min_duration_seconds is not None and (res.duration_seconds or 0.0) < min_duration_seconds:
            res.errors.append(f"Duration {res.duration_seconds}s < {min_duration_seconds}s.")
        if max_duration_seconds is not None and (res.duration_seconds or 0.0) > max_duration_seconds:
            res.errors.append(f"Duration {res.duration_seconds}s > {max_duration_seconds}s.")
        if expected_width and res.width != expected_width:
            res.errors.append(f"Width {res.width} != expected {expected_width}.")
        if expected_height and res.height != expected_height:
            res.errors.append(f"Height {res.height} != expected {expected_height}.")
        if ffmpeg_path and not res.errors:
            ok, msg = decode_check(p, ffmpeg_path)
            if not ok:
                res.errors.append(f"Full decode check failed: {msg}")
        elif not ffmpeg_path:
            res.warnings.append("ffmpeg not available: full decode check skipped.")
    res.valid = len(res.errors) == 0
    if not res.valid:
        res.verification_level, res.fully_verified = "none", False
    elif res.used_ffprobe and ffmpeg_path:
        res.verification_level, res.fully_verified = "decoded", True
    elif res.used_ffprobe:
        res.verification_level, res.fully_verified = "structure", True
    return res


def verify_workspace_organization(project_dir: str | Path) -> dict[str, Any]:
    root = Path(project_dir)
    req = ["assets/footage", "assets/music", "assets/sfx", "exports", "screenshots"]
    missing = [d for d in req if not (root / d).is_dir()]
    issues = []
    if not (root / "project_state.json").is_file():
        issues.append("Missing project_state.json")
    if missing:
        issues.append(f"Missing dirs: {', '.join(missing)}")
    broken: list[str] = []
    partial: list[str] = []
    count = 0
    mf = root / "assets_manifest.json"
    if mf.is_file():
        try:
            items = json.loads(mf.read_text(encoding="utf-8")).get("assets") or []
        except (ValueError, OSError) as exc:
            items = []
            issues.append(f"assets_manifest.json unreadable: {exc}")
        count = len(items)
        broken = [str(i.get("local_path")) for i in items if not i.get("local_path") or not Path(i["local_path"]).is_file()]
        partial = [str(i.get("local_path")) for i in items
                   if not is_fully_verified(i.get("verification_level")) and i.get("local_path") not in broken]
        if partial:
            issues.append(f"{len(partial)} asset(s) are only header-checked (install ffprobe and re-verify): {partial}")
        if broken:
            issues.append(f"Missing manifest files: {broken}")
    return {"project_dir": str(root), "valid": len(issues) == 0, "manifest_asset_count": count, "broken_asset_paths": broken,
            "partially_verified_assets": partial, "issues": issues}


def compare_ui_screenshots(before_path: str | Path, after_path: str | Path, min_changed_ratio: float = 0.002,
                           region: tuple[int, int, int, int] | list[int] | None = None) -> dict[str, Any]:
    '''Compare two screenshots.

    Both must have identical pixel dimensions (capture them with the same settings);
    otherwise they are reported as not comparable instead of being silently resized,
    because a resized comparison could "confirm" a change that never happened.
    `region` = (left, top, right, bottom) restricts the comparison, e.g. to the timeline,
    so that a ticking clock or moving cursor elsewhere does not count as evidence.
    '''
    p1, p2 = Path(before_path), Path(after_path)
    if not p1.is_file() or not p2.is_file():
        raise FileNotFoundError(f"Missing screenshot(s): {p1}, {p2}")
    with Image.open(p1) as raw1, Image.open(p2) as raw2:
        im1, im2 = raw1.convert("RGB"), raw2.convert("RGB")
    if im1.size != im2.size:
        return {"comparable": False, "changed": False, "changed_pixel_ratio": None, "diff_bounding_box": None,
                "size_before": list(im1.size), "size_after": list(im2.size),
                "note": "Screenshots have different dimensions; recapture both with identical settings."}
    if region is not None:
        box = tuple(int(v) for v in region)
        if len(box) != 4 or not (0 <= box[0] < box[2] <= im1.size[0] and 0 <= box[1] < box[3] <= im1.size[1]):
            raise ValueError(f"region {list(region)} must be (left, top, right, bottom) inside {list(im1.size)}")
        im1, im2 = im1.crop(box), im2.crop(box)
    diff = ImageChops.difference(im1, im2)
    hist = diff.convert("L").histogram()
    total = im1.size[0] * im1.size[1]
    ratio = sum(hist[9:]) / float(total) if total else 0.0
    bbox = diff.getbbox()
    return {"comparable": True, "changed": ratio >= min_changed_ratio, "changed_pixel_ratio": round(ratio, 6),
            "diff_bounding_box": list(bbox) if bbox else None, "region": list(region) if region else None}
