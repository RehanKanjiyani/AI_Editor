'''Generates small, genuine test videos with FFmpeg's lavfi sources (deterministic content, no downloads).

Used ONLY by tests (and never as editing output): they stand in for "footage" and "a reference video" so the analysis
code can be checked against known cut times, black frames, freezes and loudness.
'''
import shutil, subprocess
from pathlib import Path

FFMPEG = shutil.which("ffmpeg")


def _src(src: str, size: str, fps: int, dur: float) -> str:
    if src == "black":
        return f"color=c=black:s={size}:r={fps}:d={dur}"
    if src.startswith("color:"):
        return f"color=c={src.split(':', 1)[1]}:s={size}:r={fps}:d={dur}"
    return f"{src}=s={size}:r={fps}:d={dur}"


def make_video(path: Path, segments: list[tuple[str, float]], size: str = "160x284", fps: int = 25,
               audio: str | None = "sine", xfade_after: dict[int, float] | None = None, volume: float = 0.3) -> Path:
    '''segments: [(source, seconds)], source = "color:red" | "testsrc2" | "testsrc" | "rgbtestsrc" | "black".
    audio: None | "sine" | "loud" (heavily clipped) | "silence". xfade_after: {segment_index: fade_seconds} makes the
    boundary after that segment a dissolve (the overall length shrinks by the fade).'''
    xf = xfade_after or {}
    cmd = [FFMPEG, "-v", "error", "-y"]
    for src, dur in segments:
        cmd += ["-f", "lavfi", "-i", _src(src, size, fps, dur)]
    n = len(segments)
    total = sum(d for _, d in segments) - sum(xf.values())
    norm = f"settb=1/{fps},fps={fps}"
    chains = [f"[{i}:v]{norm}[n{i}]" for i in range(n)] if n > 1 else []
    label, t_acc = "[n0]", segments[0][1]
    for i in range(1, n):
        fade = xf.get(i - 1)
        if fade:
            chains.append(f"{label}[n{i}]xfade=transition=fade:duration={fade}:offset={t_acc - fade:.3f},{norm}[v{i}]")
            t_acc += segments[i][1] - fade
        else:
            chains.append(f"{label}[n{i}]concat=n=2:v=1:a=0,{norm}[v{i}]")
            t_acc += segments[i][1]
        label = f"[v{i}]"
    if audio:
        src = "anullsrc=r=44100:cl=mono" if audio == "silence" else f"sine=frequency=440:sample_rate=44100:duration={total}"
        cmd += ["-f", "lavfi", "-i", src]
    if chains:
        cmd += ["-filter_complex", ";".join(chains)]
    cmd += ["-map", label if chains else "0:v", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    if audio:
        cmd += ["-map", f"{n}:a", "-af", "volume=12" if audio == "loud" else f"volume={volume}", "-c:a", "aac", "-b:a", "96k"]
    else:
        cmd += ["-an"]
    cmd += ["-t", f"{total}", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not path.is_file():
        raise RuntimeError("ffmpeg failed to make the test video: " + r.stderr[-600:])
    return path


def render_segments(path: Path, parts: list[tuple[Path, float, float] | tuple[str, float]], size: str = "160x284", fps: int = 25,
                    audio: str | None = "sine", volume: float = 0.3) -> Path:
    '''TEST STAND-IN for a CapCut export: concatenates (source, in, out) excerpts, or ("black", seconds) gaps, scaled to `size`.
    The product never does this; tests use it to create an "export" whose defects are known.'''
    cmd = [FFMPEG, "-v", "error", "-y"]
    labels = []
    for i, part in enumerate(parts):
        if part[0] == "black":
            cmd += ["-f", "lavfi", "-i", f"color=c=black:s={size}:r={fps}:d={part[1]}"]
        else:
            src, a, b = part
            cmd += ["-ss", f"{a}", "-t", f"{b - a}", "-i", str(src)]
        labels.append(f"[{i}:v]scale={size.replace('x', ':')},setsar=1,fps={fps},format=yuv420p[p{i}]")
    total = sum((p[1] if p[0] == "black" else p[2] - p[1]) for p in parts)
    fc = ";".join(labels) + ";" + "".join(f"[p{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]"
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=44100:duration={total}"]
    cmd += ["-filter_complex", fc, "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    if audio:
        cmd += ["-map", f"{len(parts)}:a", "-af", "volume=12" if audio == "loud" else f"volume={volume}", "-c:a", "aac"]
    else:
        cmd += ["-an"]
    cmd += ["-t", f"{total}", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not path.is_file():
        raise RuntimeError("render_segments failed: " + r.stderr[-600:])
    return path
