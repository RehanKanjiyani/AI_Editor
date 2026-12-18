from __future__ import annotations
import hashlib
import re
import sys
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageStat

from core.errors import AIVEError


class CaptureError(AIVEError):
    pass


def _enable_dpi_awareness() -> None:
    '''Windows: capture physical pixels instead of DPI-virtualised ones.'''
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass  # best effort; capture still works, possibly at scaled size


def default_grab(region: tuple[int, int, int, int] | None = None) -> Image.Image:
    '''Grab the whole virtual desktop (all monitors on Windows) or a region.'''
    try:
        from PIL import ImageGrab
    except ImportError as exc:  # pragma: no cover - Pillow always ships ImageGrab
        raise CaptureError(f"PIL.ImageGrab unavailable: {exc}") from None
    _enable_dpi_awareness()
    try:
        kwargs: dict[str, Any] = {}
        if region is not None:
            kwargs["bbox"] = region
        if sys.platform == "win32":
            kwargs["all_screens"] = True
        return ImageGrab.grab(**kwargs)
    except Exception as exc:
        raise CaptureError(
            f"Screen capture failed: {exc}. On Windows this usually means the session is locked, "
            "disconnected (minimised RDP) or running as a service without a desktop."
        ) from None


def next_screenshot_path(screenshots_dir: Path, label: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", label.strip().lower()).strip("_")[:40] or "shot"
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    n = 1 + max((int(m.group(1)) for f in screenshots_dir.glob("*.png")
                 if (m := re.match(r"^(\d{4})_", f.name))), default=0)
    return screenshots_dir / f"{n:04d}_{safe}.png"


def capture_to_file(
    screenshots_dir: Path, label: str,
    region: tuple[int, int, int, int] | list[int] | None = None,
    grab: Callable[..., Image.Image] = default_grab,
) -> dict[str, Any]:
    '''Capture the screen into <screenshots_dir>/NNNN_<label>.png and describe it.

    The result includes `appears_blank` so a black/locked-screen capture is not
    mistaken for evidence of anything.
    '''
    box = None
    if region is not None:
        box = tuple(int(v) for v in region)
        if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1]:
            raise CaptureError(f"region must be (left, top, right, bottom) with positive size, got {list(region)}")
    img = grab(box) if box else grab()
    img = img.convert("RGB")
    dest = next_screenshot_path(screenshots_dir, label)
    img.save(dest, "PNG")
    stat = ImageStat.Stat(img.convert("L"))
    stddev = float(stat.stddev[0])
    mean = float(stat.mean[0])
    return {
        "path": str(dest.resolve()),
        "width": img.width,
        "height": img.height,
        "mean_brightness": round(mean, 2),
        "brightness_stddev": round(stddev, 2),
        "appears_blank": stddev < 1.0,
        "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
        "region": list(box) if box else None,
    }
