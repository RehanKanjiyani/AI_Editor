from __future__ import annotations
'''Source-footage index: clips -> shots -> quality flags, thumbnails, duplicates, annotations, transcripts.

Every record keeps the absolute path, content hash and (when the clip came from a provider) the manifest entry it
originated from, so any analysis result can be traced back to its original media file. Local analysis is
objective (cuts, exposure, sharpness, motion, duplicates). SEMANTIC content (subjects, actions, framing) comes from
annotations written by whichever model or person looked at the thumbnails; nothing here depends on one AI provider.
'''
from pathlib import Path
from typing import Any
from PIL import Image, ImageDraw
from core.analysis import audio as A, signals as S, text as T
from core.analysis.common import analysis_dir, fingerprint, now_iso, read_json, write_json

SCHEMA_VERSION = 1
BLOCKING_FLAGS = ("black", "too_dark", "overexposed", "blurry")
DUP_HAMMING = 6
FULL_COVER_FRACTION = 0.5   # annotations must span at least this much of a shot for it to count as annotated
DUP_TOLERANCE_S = 0.05
SHEET_COLS, SHEET_PER_PAGE, TILE_W = 4, 12, 200


def _ov(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _union_cover(ranges: list[tuple[float, float]], s0: float, s1: float) -> float:
    '''Seconds of [s0, s1] covered by the union of ranges.'''
    clipped = sorted((max(a, s0), min(b, s1)) for a, b in ranges if min(b, s1) > max(a, s0))
    total, cur_end = 0.0, s0
    for a, b in clipped:
        a = max(a, cur_end)
        if b > a:
            total += b - a
            cur_end = b
    return total


def shot_status(clip: dict[str, Any], shot: dict[str, Any]) -> dict[str, Any]:
    '''Inspection state of one shot. Visual inspection is recorded ONLY by annotations (what was seen) or an explicit
    "nothing relevant" mark; transcripts say what was spoken, not what was looked at, and technical metrics never count.'''
    s0, s1 = shot["start"], shot["end"]
    anns = [a for a in clip.get("annotations", []) if _ov(a["start"], a["end"], s0, s1) > 0.0]
    cover = _union_cover([(a["start"], a["end"]) for a in anns], s0, s1) / max(1e-6, s1 - s0)
    mark = (clip.get("inspected") or {}).get(str(shot["index"]))
    if anns and cover >= FULL_COVER_FRACTION:
        status = "annotated"
    elif mark and not anns:
        status = "inspected_nothing_relevant"
    elif anns:
        status = "partially_annotated"
    else:
        status = "uninspected"
    return {"index": shot["index"], "start": s0, "end": s1, "status": status, "annotation_ids": [a["id"] for a in anns],
            "annotated_fraction": round(cover, 2), "usable": bool(shot.get("usable")), "flags": list(shot.get("flags") or []),
            "inspection_note": (mark or {}).get("note"), "needs_inspection": bool(shot.get("usable")) and status in ("uninspected", "partially_annotated")}


def annotation_coverage(index: dict[str, Any], clip_id: str | None = None, limit: int = 20) -> dict[str, Any]:
    '''Which shots have been looked at. `complete` is true only when every USABLE shot is annotated or explicitly marked
    as showing nothing relevant. Unusable shots (black, too dark, ...) are reported but do not need inspection.'''
    clips = index.get("clips", {})
    if clip_id is not None:
        if clip_id not in clips:
            raise KeyError(f"Unknown clip_id {clip_id!r}.")
        clips = {clip_id: clips[clip_id]}
    per_clip, nxt = [], []
    tot = {"shots": 0, "usable_shots": 0, "annotated": 0, "partially_annotated": 0, "inspected_nothing_relevant": 0, "uninspected": 0}
    for c in clips.values():
        rows = [shot_status(c, sh) for sh in c.get("shots", [])]
        counts = {k: sum(1 for r in rows if r["status"] == k and r["usable"]) for k in ("annotated", "partially_annotated", "inspected_nothing_relevant", "uninspected")}
        per_clip.append({"clip_id": c["clip_id"], "path": c["path"], "usable": c.get("usable"), "shots": rows, **counts,
                         "complete": all(not r["needs_inspection"] for r in rows)})
        tot["shots"] += len(rows)
        tot["usable_shots"] += sum(1 for r in rows if r["usable"])
        for k, v in counts.items():
            tot[k] += v
        nxt += [{"clip_id": c["clip_id"], "shot_index": r["index"], "start": r["start"], "end": r["end"], "status": r["status"]} for r in rows if r["needs_inspection"]]
    return {"totals": tot, "complete": not nxt, "remaining": len(nxt), "next_to_inspect": nxt[:limit], "clips": per_clip,
            "note": "Only annotations and explicit nothing-relevant marks count as inspection; thumbnails existing, metrics and transcripts do not."}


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
                               "annotations": [], "inspected": {}, "transcript": None, "shots": [], "manifest": self._manifest_entry(fp["sha256"], p)}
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
    def annotate(self, clip_id: str, start: float | None = None, end: float | None = None, description: str = "", tags: list[str] | None = None,
                 subjects: list[str] | None = None, actions: list[str] | None = None, framing: str | None = None,
                 quality_note: str | None = None, author: str = "agent", shot_index: int | None = None,
                 annotation_id: str | None = None) -> dict[str, Any]:
        '''Record what is visible in a range of a clip.

        shot_index links the annotation to a shot (start/end default to that shot's range). The record stores the shots its
        range overlaps and the source file. An identical annotation (same range within 0.05 s and same description) is NOT
        added twice: the existing one is returned with duplicate=True. annotation_id updates that annotation in place
        (keeping its id, recording an edit) instead of adding another one.
        '''
        data = self.load()
        clip = data["clips"].get(clip_id)
        if not clip:
            raise KeyError(f"Unknown clip_id {clip_id!r}; call index_footage first.")
        if shot_index is not None:
            shot = next((x for x in clip["shots"] if x["index"] == shot_index), None)
            if shot is None:
                raise ValueError(f"clip {clip_id} has no shot {shot_index} (shots: {[x['index'] for x in clip['shots']]}).")
            start = shot["start"] if start is None else start
            end = shot["end"] if end is None else end
        if start is None or end is None:
            raise ValueError("Give start and end (seconds in the source clip) or a shot_index.")
        dur = clip.get("duration_seconds")
        if end <= start or start < 0 or (dur and end > dur + 0.05):
            raise ValueError(f"Annotation range {start}-{end}s must satisfy 0 <= start < end <= clip duration ({dur}).")
        if framing not in (None, "good", "ok", "poor"):
            raise ValueError("framing must be one of: good, ok, poor.")
        if not description.strip():
            raise ValueError("description is required (what is actually visible in this range).")
        desc = description.strip()
        norm = " ".join(desc.lower().split())
        existing = clip["annotations"]
        if annotation_id is None:
            for a in existing:
                if abs(a["start"] - start) <= DUP_TOLERANCE_S and abs(a["end"] - end) <= DUP_TOLERANCE_S and " ".join(a["description"].lower().split()) == norm:
                    return {**a, "duplicate": True}
        shots = [x["index"] for x in clip["shots"] if _ov(start, end, x["start"], x["end"]) > DUP_TOLERANCE_S]
        fields = {"start": start, "end": end, "description": desc, "tags": list(tags or []), "subjects": list(subjects or []), "actions": list(actions or []),
                  "framing": framing, "quality_note": quality_note, "shots": shots, "source_path": clip["path"]}
        if annotation_id is not None:
            ann = next((a for a in existing if a["id"] == annotation_id), None)
            if ann is None:
                raise KeyError(f"No annotation {annotation_id!r} on clip {clip_id}.")
            ann.update(fields)
            ann["author"], ann["updated_at"] = author, now_iso()
            ann["revisions"] = int(ann.get("revisions", 0)) + 1
            ann["duplicate"] = False
        else:
            ann = {"id": f"a{1 + max([int(a['id'][1:]) for a in existing if a['id'][1:].isdigit()] or [0])}", **fields,
                   "author": author, "added_at": now_iso(), "duplicate": False}
            existing.append(ann)
        marks = clip.setdefault("inspected", {})
        for i in shots:           # a real annotation supersedes a "nothing relevant" mark on the same shot
            marks.pop(str(i), None)
        self._save(data)
        return ann

    def mark_inspected(self, clip_id: str, shot_indices: list[int], note: str, author: str = "agent") -> dict[str, Any]:
        '''Record that these shots WERE looked at and show nothing relevant (note says what they show instead).
        Different from uninspected shots. Refused for shots that already have annotations (they are inspected).'''
        if not note or len(note.strip()) < 3:
            raise ValueError("note is required: say briefly what these shots show (e.g. 'empty corridor, no people').")
        data = self.load()
        clip = data["clips"].get(clip_id)
        if not clip:
            raise KeyError(f"Unknown clip_id {clip_id!r}.")
        by_idx = {x["index"]: x for x in clip["shots"]}
        bad = [i for i in shot_indices if i not in by_idx]
        if bad or not shot_indices:
            raise ValueError(f"Unknown shot index(es) {bad or shot_indices} for clip {clip_id} (shots: {sorted(by_idx)}).")
        marks = clip.setdefault("inspected", {})
        done, skipped = [], []
        for i in dict.fromkeys(shot_indices):
            if shot_status(clip, by_idx[i])["annotation_ids"]:
                skipped.append({"shot_index": i, "reason": "already annotated"})
                continue
            marks[str(i)] = {"note": note.strip(), "author": author, "at": now_iso()}
            done.append(i)
        self._save(data)
        return {"clip_id": clip_id, "marked": done, "skipped": skipped}

    def coverage(self, clip_id: str | None = None, limit: int = 20) -> dict[str, Any]:
        return annotation_coverage(self.load(), clip_id, limit)

    def set_transcript(self, clip_id: str, segments: list[dict[str, Any]], backend: str) -> dict[str, Any]:
        data = self.load()
        if clip_id not in data["clips"]:
            raise KeyError(f"Unknown clip_id {clip_id!r}.")
        data["clips"][clip_id]["transcript"] = {"segments": segments, "backend": backend, "imported_at": now_iso()}
        self._save(data)
        return {"clip_id": clip_id, "segments": len(segments)}

    # ------------------------------------------------------------------ views
    def contact_sheet_page(self, clip_id: str | None = None, page: int = 1, per_page: int = SHEET_PER_PAGE, cols: int = SHEET_COLS,
                           only_uninspected: bool = False) -> dict[str, Any]:
        '''One page of a contact sheet. Shots are ordered (clip order, then shot index) and EVERY indexed shot of the scope gets a
        tile (a shot without a keyframe gets a labelled placeholder), split into pages of `per_page`; nothing is dropped. Each
        tile is labelled with its clip id, shot number and source-time range, and its inspection status. With clip_id=None the
        scope is the whole project. only_uninspected=True lists just the usable shots that still need inspection: that set shrinks
        as you annotate, so keep asking for page 1.'''
        if page < 1 or per_page < 1 or cols < 1:
            raise ValueError("page, per_page and cols must be >= 1.")
        index = self.load()
        clips = index["clips"]
        if clip_id is not None and clip_id not in clips:
            raise KeyError(f"Unknown clip_id {clip_id!r}.")
        scope = [clips[clip_id]] if clip_id else list(clips.values())
        entries = []
        for c in scope:
            for sh in c["shots"]:
                st = shot_status(c, sh)
                if only_uninspected and not st["needs_inspection"]:
                    continue
                entries.append((c, sh, st))
        if not entries:
            raise S.AnalysisError("No shots to show" + (" (everything usable has been inspected)." if only_uninspected else ": index footage first."))
        total_pages = (len(entries) + per_page - 1) // per_page
        if page > total_pages:
            raise ValueError(f"page {page} is beyond the last page ({total_pages}).")
        chunk = entries[(page - 1) * per_page: page * per_page]
        tiles, listing = [], []
        for c, sh, st in chunk:
            tp = Path(sh.get("thumbnail") or "")
            tp = tp if tp.is_absolute() else self.project_dir / tp
            if sh.get("thumbnail") and tp.is_file():
                with Image.open(tp) as im:
                    body = im.convert("RGB").resize((TILE_W, max(1, int(TILE_W * im.height / im.width))))
            else:
                body = Image.new("RGB", (TILE_W, int(TILE_W * 9 / 16)), (60, 20, 20))
                ImageDraw.Draw(body).text((8, 8), "no keyframe extracted", fill=(255, 200, 200))
            tile = Image.new("RGB", (TILE_W, body.height + 26), (0, 0, 0))
            tile.paste(body, (0, 26))
            d = ImageDraw.Draw(tile)
            tag = {"annotated": "ANNOTATED", "inspected_nothing_relevant": "SEEN-NOTHING", "partially_annotated": "PARTIAL", "uninspected": "TO INSPECT"}[st["status"]]
            if not st["usable"]:
                tag = "UNUSABLE " + ",".join(st["flags"])[:14]
            d.text((3, 1), f"{c['clip_id']} shot #{sh['index']}", fill=(255, 255, 255))
            d.text((3, 13), f"{sh['start']:.2f}-{sh['end']:.2f}s  {tag}", fill=(255, 220, 120))
            tiles.append(tile)
            listing.append({"clip_id": c["clip_id"], "shot_index": sh["index"], "start": sh["start"], "end": sh["end"], "source_path": c["path"],
                            "status": st["status"], "usable": st["usable"], "flags": st["flags"]})
        th = max(t.height for t in tiles)
        ncols = min(cols, len(tiles))
        rows = (len(tiles) + ncols - 1) // ncols
        sheet = Image.new("RGB", (ncols * TILE_W, rows * th), (20, 20, 20))
        for i, t in enumerate(tiles):
            sheet.paste(t, ((i % ncols) * TILE_W, (i // ncols) * th))
        scope_name = clip_id or "all_clips"
        out = self.thumbs / "_sheets" / f"{scope_name}{'_todo' if only_uninspected else ''}_p{page:03d}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=85)
        nxt = page + 1 if page < total_pages else None
        return {"path": str(out), "page": page, "total_pages": total_pages, "per_page": per_page, "shots_on_page": len(chunk), "total_shots": len(entries),
                "next_page": nxt, "tiles": listing, "scope": scope_name, "only_uninspected": only_uninspected,
                "next_call": (f"make_contact_sheet(clip_id={clip_id!r}, page={nxt}, only_uninspected={only_uninspected})" if nxt else
                              "last page: annotate what you saw, then check get_annotation_coverage")}

    def contact_sheet(self, clip_id: str, cols: int = SHEET_COLS, page: int = 1, per_page: int = SHEET_PER_PAGE) -> Path:
        '''Path of one page of a clip's contact sheet (all pages exist; see contact_sheet_page for paging data).'''
        return Path(self.contact_sheet_page(clip_id, page, per_page, cols)["path"])

    def summary(self, clip_id: str | None = None) -> dict[str, Any]:
        data = self.load()
        def brief(c: dict[str, Any]) -> dict[str, Any]:
            return {"clip_id": c["clip_id"], "path": c["path"], "duration_seconds": c.get("duration_seconds"), "usable": c.get("usable"),
                    "unusable_reasons": c.get("unusable_reasons"), "shots": len(c.get("shots", [])),
                    "usable_shots": sum(1 for s in c.get("shots", []) if s.get("usable")), "has_audio": (c.get("audio") or {}).get("has_audio"),
                    "annotations": len(c.get("annotations", [])),
                    "uninspected_usable_shots": sum(1 for sh in c.get("shots", []) if shot_status(c, sh)["needs_inspection"]), "has_transcript": bool(c.get("transcript")), "flags": c.get("flags"),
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
