from __future__ import annotations
'''Source-footage index: clips -> shots -> quality flags, thumbnails, duplicates, annotations, transcripts.

Every record keeps the absolute path, content hash and (when the clip came from a provider) the manifest entry it
originated from, so any analysis result can be traced back to its original media file. Local analysis is
objective (cuts, exposure, sharpness, motion, duplicates). SEMANTIC content (subjects, actions, framing) comes from
annotations written by whichever model or person looked at the thumbnails; nothing here depends on one AI provider.
'''
import json
from pathlib import Path
from typing import Any
from PIL import Image, ImageDraw
from core.analysis import audio as A, signals as S, text as T
from core.analysis.common import analysis_dir, fingerprint, now_iso, read_json, write_json

SCHEMA_VERSION = 1
BLOCKING_FLAGS = ("black", "too_dark", "overexposed", "blurry")
DUP_HAMMING = 6


class FootageIndex:
    def __init__(self, project_dir: str | Path, ffmpeg: str | None, ffprobe: str | None) -> None:
        self.project_dir = Path(project_dir)
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.path = analysis_dir(self.project_dir) / "footage_index.json"
        self.thumbs = analysis_dir(self.project_dir) / "thumbs"

    # ------------------------------------------------------------------ storage
    def load(self) -> dict[str, Any]:
        d = read_json(self.path, None)
        return d if isinstance(d, dict) and "clips" in d else {"schema_version": SCHEMA_VERSION, "clips": {}, "duplicates": [], "updated_at": None}

    def _save(self, data: dict[str, Any]) -> None:
        data["updated_at"] = now_iso()
        write_json(self.path, data)

    def _manifest_entry(self, sha: str, path: Path) -> dict[str, Any] | None:
        mf = read_json(self.project_dir / "assets_manifest.json", {}) or {}
        for a in mf.get("assets", []):
            if a.get("sha256") == sha or (a.get("local_path") and Path(a["local_path"]).resolve() == path.resolve()):
                return {k: a.get(k) for k in ("canonical_key", "provider", "provider_id", "title", "source_url", "license", "author", "media_type")}
        return None

    # ------------------------------------------------------------------ indexing
    def index_clip(self, path: str | Path, max_seconds: float = 600.0, force: bool = False) -> dict[str, Any]:
        if not (self.ffmpeg and self.ffprobe):
            raise S.AnalysisError("ffmpeg and ffprobe are required to index footage (install FFmpeg or set FFMPEG_PATH/FFPROBE_PATH).")
        p = Path(path)
        fp = fingerprint(p)
        clip_id = fp["sha256"][:12]
        data = self.load()
        existing = data["clips"].get(clip_id)
        if existing and not force:
            if str(p.resolve()) not in existing["paths"]:
                existing["paths"].append(str(p.resolve()))
                self._save(data)
            return {**existing, "already_indexed": True}
        info = S.probe(p, self.ffprobe)
        rec: dict[str, Any] = {"clip_id": clip_id, "path": str(p.resolve()), "paths": [str(p.resolve())], "sha256": fp["sha256"],
                               "size_bytes": fp["size_bytes"], "indexed_at": now_iso(), "probe": info, "flags": [], "limitations": [],
                               "annotations": [], "transcript": None, "shots": [], "manifest": self._manifest_entry(fp["sha256"], p)}
        rel = None
        try:
            rel = p.resolve().relative_to(self.project_dir.resolve()).as_posix()
        except ValueError:
            pass
        rec["project_relative_path"] = rel
        if not info["has_video"]:
            rec.update(usable=False, unusable_reasons=["no_video_stream"])
            data["clips"][clip_id] = rec
            self._save(data)
            return rec
        duration = info["duration_seconds"]
        if not info["duration_known"]:
            duration = S.measure_duration_by_decode(p, self.ffmpeg)
            rec["flags"].append("duration_unknown_in_container")
            rec["limitations"].append("Container reports no duration; " + ("measured by decoding." if duration else "could not be measured, analysed first %.0fs only." % max_seconds))
        rec["duration_seconds"] = duration
        span = min(max_seconds, duration) if duration else max_seconds
        if duration and duration > max_seconds:
            rec["limitations"].append(f"Only the first {max_seconds:.0f}s of {duration:.0f}s were analysed.")
        fps = 10.0 if span <= 120 else 6.0
        sig = S.analyze_frames(S.sample_gray_frames(p, self.ffmpeg, fps=fps, duration=span), fps)
        rec["analysis_fps"] = fps
        rec["black_segments"], rec["freeze_segments"] = sig["black_segments"], sig["freeze_segments"]
        rec["letterboxed"] = sig["letterboxed"] or sig["pillarboxed"]
        tdir = self.thumbs / clip_id
        for sh in sig["shots"]:
            mid = (sh["start"] + sh["end"]) / 2
            shot = {k: sh[k] for k in ("index", "start", "end", "duration", "mean_motion", "mean_luma")}
            thumb = tdir / f"shot_{sh['index']:03d}.jpg"
            try:
                S.extract_frame(p, self.ffmpeg, mid, thumb, width=240)
                with Image.open(thumb) as im:
                    shot["metrics"] = S.image_metrics(im)
                shot["thumbnail"] = thumb.relative_to(self.project_dir).as_posix() if thumb.is_relative_to(self.project_dir) else str(thumb)
            except S.AnalysisError as exc:
                shot["metrics"] = None
                rec["limitations"].append(f"shot {sh['index']}: no keyframe ({exc})")
            shot["flags"] = self._shot_flags(shot, sig)
            shot["usable"] = not any(f in BLOCKING_FLAGS for f in shot["flags"])
            rec["shots"].append(shot)
        if info["has_audio"]:
            try:
                prof = A.analyze_audio(p, self.ffmpeg, True, with_loudness=False, duration=span)
                rec["audio"] = {k: prof.get(k) for k in ("approx_rms_db", "peak_db", "silence_ratio", "clipped_sample_ratio", "bpm")}
                rec["audio"]["has_audio"] = True
            except S.AnalysisError as exc:
                rec["audio"] = {"has_audio": True, "error": str(exc)}
        else:
            rec["audio"] = {"has_audio": False}
        usable = [s for s in rec["shots"] if s["usable"]]
        rec["usable"] = bool(usable)
        rec["unusable_reasons"] = [] if usable else sorted({f for s in rec["shots"] for f in s["flags"] if f in BLOCKING_FLAGS} or {"no_shots"})
        data["clips"][clip_id] = rec
        self._recompute_duplicates(data)
        self._save(data)
        return rec

    @staticmethod
    def _shot_flags(shot: dict[str, Any], sig: dict[str, Any]) -> list[str]:
        flags: list[str] = []
        m = shot.get("metrics")
        if shot["mean_luma"] < 14:
            flags.append("black")
        if m:
            if m["dark_fraction"] > 0.6 or (m["mean_luma"] < 35 and "black" not in flags):
                flags.append("too_dark")
            if m["bright_fraction"] > 0.4 or m["mean_luma"] > 225:
                flags.append("overexposed")
            if m["sharpness"] < 20 and "black" not in flags:
                flags.append("blurry")
        else:
            flags.append("no_keyframe")
        if shot["duration"] < 0.5:
            flags.append("too_short")
        frozen = sum(max(0.0, min(f["end"], shot["end"]) - max(f["start"], shot["start"])) for f in sig["freeze_segments"])
        if shot["duration"] > 0 and frozen / shot["duration"] > 0.8 and "black" not in flags:
            flags.append("static")
        if m and not (0.15 <= m["edge_centroid"][0] <= 0.85 and 0.15 <= m["edge_centroid"][1] <= 0.85):
            flags.append("framing_uncertain")
        return flags

    def _recompute_duplicates(self, data: dict[str, Any]) -> None:
        '''Group shots with near-identical keyframes (perceptual hash). The sharpest one stays the primary.'''
        refs = []
        for cid, c in data["clips"].items():
            for s in c.get("shots", []):
                if not (s.get("metrics") and s["metrics"].get("dhash")) or "black" in s.get("flags", []) or "too_dark" in s.get("flags", []):
                    continue
                h = int(s["metrics"]["dhash"], 16)
                if not 10 <= bin(h).count("1") <= 54:  # near-flat image: its hash carries no information
                    continue
                refs.append((cid, s["index"], h, s["metrics"]["sharpness"]))
        groups: list[list[tuple[str, int, int, float]]] = []
        for r in refs:
            for g in groups:
                if S.hamming(r[2], g[0][2]) <= DUP_HAMMING:
                    g.append(r)
                    break
            else:
                groups.append([r])
        dups = []
        for c in data["clips"].values():
            for s in c.get("shots", []):
                s.pop("duplicate_of", None)
        for g in groups:
            if len(g) < 2:
                continue
            best = max(g, key=lambda r: r[3])
            dups.append({"primary": f"{best[0]}:{best[1]}", "duplicates": [f"{r[0]}:{r[1]}" for r in g if r is not best]})
            for r in g:
                if r is not best:
                    next(s for s in data["clips"][r[0]]["shots"] if s["index"] == r[1])["duplicate_of"] = f"{best[0]}:{best[1]}"
        data["duplicates"] = dups

    # ------------------------------------------------------------------ annotations & transcripts
    def annotate(self, clip_id: str, start: float, end: float, description: str, tags: list[str] | None = None,
                 subjects: list[str] | None = None, actions: list[str] | None = None, framing: str | None = None,
                 quality_note: str | None = None, author: str = "agent") -> dict[str, Any]:
        data = self.load()
        clip = data["clips"].get(clip_id)
        if not clip:
            raise KeyError(f"Unknown clip_id {clip_id!r}; call index_footage first.")
        dur = clip.get("duration_seconds")
        if end <= start or start < 0 or (dur and end > dur + 0.05):
            raise ValueError(f"Annotation range {start}-{end}s must satisfy 0 <= start < end <= clip duration ({dur}).")
        if framing not in (None, "good", "ok", "poor"):
            raise ValueError("framing must be one of: good, ok, poor.")
        if not description.strip():
            raise ValueError("description is required (what is actually visible in this range).")
        ann = {"id": f"a{len(clip['annotations']) + 1}", "start": start, "end": end, "description": description.strip(),
               "tags": list(tags or []), "subjects": list(subjects or []), "actions": list(actions or []), "framing": framing,
               "quality_note": quality_note, "author": author, "added_at": now_iso(), "source_path": clip["path"]}
        clip["annotations"].append(ann)
        self._save(data)
        return ann

    def set_transcript(self, clip_id: str, segments: list[dict[str, Any]], backend: str) -> dict[str, Any]:
        data = self.load()
        if clip_id not in data["clips"]:
            raise KeyError(f"Unknown clip_id {clip_id!r}.")
        data["clips"][clip_id]["transcript"] = {"segments": segments, "backend": backend, "imported_at": now_iso()}
        self._save(data)
        return {"clip_id": clip_id, "segments": len(segments)}

    # ------------------------------------------------------------------ views
    def contact_sheet(self, clip_id: str, cols: int = 4) -> Path:
        '''One image of every shot's keyframe with index and time, so a model/person can look at the clip cheaply.'''
        clip = self.load()["clips"].get(clip_id)
        if not clip:
            raise KeyError(f"Unknown clip_id {clip_id!r}.")
        tiles = []
        for s in clip["shots"][:48]:
            tp = Path(s.get("thumbnail", ""))
            tp = tp if tp.is_absolute() else self.project_dir / tp
            if tp.is_file():
                with Image.open(tp) as im:
                    tile = im.convert("RGB").resize((160, int(160 * im.height / im.width)))
                d = ImageDraw.Draw(tile)
                d.rectangle([0, 0, 118, 12], fill=(0, 0, 0))
                d.text((2, 0), f"#{s['index']} {s['start']:.1f}-{s['end']:.1f}s", fill=(255, 255, 255))
                tiles.append(tile)
        if not tiles:
            raise S.AnalysisError("No keyframes available for this clip.")
        th = max(t.height for t in tiles)
        rows = (len(tiles) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * 160, rows * th), (20, 20, 20))
        for i, t in enumerate(tiles):
            sheet.paste(t, ((i % cols) * 160, (i // cols) * th))
        out = self.thumbs / clip_id / "contact_sheet.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=85)
        return out

    def summary(self, clip_id: str | None = None) -> dict[str, Any]:
        data = self.load()
        def brief(c: dict[str, Any]) -> dict[str, Any]:
            return {"clip_id": c["clip_id"], "path": c["path"], "duration_seconds": c.get("duration_seconds"), "usable": c.get("usable"),
                    "unusable_reasons": c.get("unusable_reasons"), "shots": len(c.get("shots", [])),
                    "usable_shots": sum(1 for s in c.get("shots", []) if s.get("usable")), "has_audio": (c.get("audio") or {}).get("has_audio"),
                    "annotations": len(c.get("annotations", [])), "has_transcript": bool(c.get("transcript")), "flags": c.get("flags"),
                    "provider": (c.get("manifest") or {}).get("provider"), "limitations": c.get("limitations")}
        if clip_id:
            c = data["clips"].get(clip_id)
            if not c:
                raise KeyError(f"Unknown clip_id {clip_id!r}.")
            return c
        return {"clip_count": len(data["clips"]), "clips": [brief(c) for c in data["clips"].values()], "duplicates": data.get("duplicates", [])}

    def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        '''Match the query against annotations and transcripts ONLY (never file names).'''
        qt = T.tokens(query)
        hits = []
        for c in self.load()["clips"].values():
            for a in c.get("annotations", []):
                cov, terms = T.coverage(qt, " ".join([a["description"], *a["tags"], *a["subjects"], *a["actions"]]))
                if cov > 0:
                    hits.append({"clip_id": c["clip_id"], "source_path": c["path"], "start": a["start"], "end": a["end"], "score": round(cov, 3),
                                 "matched_terms": terms, "from": "annotation", "text": a["description"]})
            for s in (c.get("transcript") or {}).get("segments", []):
                cov, terms = T.coverage(qt, s["text"])
                if cov > 0:
                    hits.append({"clip_id": c["clip_id"], "source_path": c["path"], "start": s["start"], "end": s["end"], "score": round(cov * 0.8, 3),
                                 "matched_terms": terms, "from": "transcript", "text": s["text"]})
        return sorted(hits, key=lambda h: -h["score"])[:limit]
