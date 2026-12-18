from __future__ import annotations
'''Speech transcripts: import them (SRT / JSON segments, from any tool or model) or transcribe locally with
faster-whisper if it is installed. No transcription backend is required; when none is available the caller
is told exactly that.'''
import re
from pathlib import Path
from typing import Any

_TS = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")


def _sec(m: re.Match[str]) -> float:
    h, mi, s, ms = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000.0


def parse_srt(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = [l for l in block.split("\n") if l.strip()]
        for i, line in enumerate(lines):
            if "-->" in line:
                a, b = line.split("-->", 1)
                ma, mb = _TS.search(a), _TS.search(b)
                if ma and mb:
                    out.append({"start": _sec(ma), "end": _sec(mb), "text": " ".join(lines[i + 1:]).strip()})
                break
    return [s for s in out if s["text"] and s["end"] > s["start"]]


def normalise_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for s in segments:
        try:
            a, b, t = float(s["start"]), float(s["end"]), str(s["text"]).strip()
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Each segment needs numeric start/end and text; got {s!r}") from None
        if b <= a or not t:
            raise ValueError(f"Invalid segment (end must be after start, text non-empty): {s!r}")
        out.append({"start": a, "end": b, "text": t})
    return out


def transcribe(path: str | Path, model_size: str = "tiny") -> dict[str, Any]:
    '''Local CPU transcription with faster-whisper (int8). Returns available=False when not installed.'''
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        return {"available": False, "segments": [],
                "reason": "faster-whisper is not installed (optional: pip install faster-whisper). "
                          "Alternatively import a transcript from any tool with import_transcript."}
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segs, info = model.transcribe(str(path), vad_filter=True)
    return {"available": True, "language": info.language, "backend": f"faster-whisper/{model_size}",
            "segments": [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segs if s.text.strip()]}
