'''A SIMULATED desktop-control MCP server used only to test adapters/desktop_control.py logic.

It imitates the tool names, parameters and (importantly) the error convention of
rwarx/opencode-computer-use: failures are returned as ordinary text starting with "ERROR (", not as MCP
isError. It controls no real desktop. Passing tests against it prove our diagnostic parses and judges
results correctly; they do NOT prove the real backend works on Windows.

Mode via env FAKE_DESKTOP_MODE: ok | no_capcut | blank | error_text | no_mouse_position
'''
import base64, io, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mcp.types import ImageContent, TextContent  # noqa: E402
from PIL import Image  # noqa: E402

from mcp_servers.stdio_fallback import create_mcp_server  # noqa: E402

MODE = os.environ.get("FAKE_DESKTOP_MODE", "ok")
mcp = create_mcp_server("fake-desktop")
_active = {"title": "Terminal"}


def _png(blank: bool) -> str:
    img = Image.new("RGB", (160, 90), (0, 0, 0))
    if not blank:
        px = img.load()
        for x in range(160):
            for y in range(90):
                px[x, y] = ((x * 3) % 256, (y * 5) % 256, (x + y) % 256)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


@mcp.tool()
def computer_screenshot(monitor: int = 0, scale: float = 1.0) -> list[TextContent | ImageContent]:
    '''Capture the screen.'''
    if MODE == "error_text":
        return [TextContent(type="text", text="ERROR (computer_screenshot): capture failed")]
    return [TextContent(type="text", text="Screenshot 160x90 scale=1.0"),
            ImageContent(type="image", data=_png(MODE == "blank"), mimeType="image/png")]


@mcp.tool()
def computer_list_windows(limit: int = 50) -> str:
    '''List windows.'''
    if MODE == "no_capcut":
        return "1. Terminal\n2. Notepad"
    return "1. Terminal\n2. CapCut - My Project"


@mcp.tool()
def computer_get_active_window() -> str:
    '''Active window.'''
    return f"Active window: {_active['title']}"


@mcp.tool()
def computer_focus_window(target: str) -> str:
    '''Focus a window.'''
    if MODE == "no_capcut":
        return f"ERROR (computer_focus_window): no window matching {target}"
    _active["title"] = "CapCut - My Project"
    return f"Focused: {_active['title']}"


@mcp.tool()
def computer_wait(seconds: float = 1.0) -> str:
    '''Wait.'''
    return f"Waited {seconds:.1f}s."


@mcp.tool()
def computer_mouse_click(x: int, y: int, button: str = "left", screenshot_after: bool = True, monitor: int = 0) -> str:
    '''Click (stub: does nothing).'''
    return f"Clicked ({x},{y}) {button}"


@mcp.tool()
def computer_mouse_drag(from_x: int, from_y: int, to_x: int, to_y: int, button: str = "left", screenshot_after: bool = True, monitor: int = 0) -> str:
    '''Drag (stub).'''
    return f"Dragged ({from_x},{from_y})->({to_x},{to_y})"


@mcp.tool()
def computer_mouse_scroll(x: int, y: int, clicks: int = 3, horizontal: bool = False, screenshot_after: bool = True, monitor: int = 0) -> str:
    '''Scroll (stub).'''
    return f"Scrolled {clicks}"


@mcp.tool()
def computer_hotkey(keys: list[str], screenshot_after: bool = False, monitor: int = 0) -> str:
    '''Hotkey (stub).'''
    return "Pressed " + "+".join(keys)


@mcp.tool()
def computer_key(key: str, screenshot_after: bool = False, monitor: int = 0) -> str:
    '''Key (stub).'''
    return f"Pressed {key}"


@mcp.tool()
def computer_type(text: str, interval: float = 0.0, use_clipboard: bool = False, screenshot_after: bool = True, monitor: int = 0) -> str:
    '''Type (stub).'''
    return f"Typed {len(text)} chars"


@mcp.tool()
def computer_mouse_position() -> str:
    '''Pointer position.'''
    if MODE in ("error_text", "no_mouse_position"):
        return "ERROR (computer_mouse_position): unavailable"
    return "Mouse at (640, 360)"


@mcp.tool()
def computer_mouse_move(x: int, y: int, screenshot_after: bool = False, monitor: int = 0) -> str:
    '''Move (stub).'''
    return f"Moved to ({x},{y})"


@mcp.tool()
def computer_mouse_double_click(x: int, y: int, screenshot_after: bool = True, monitor: int = 0) -> str:
    '''Double click (stub).'''
    return f"Double-clicked ({x},{y})"


@mcp.tool()
def computer_mouse_down(button: str = "left") -> str:
    '''Press (stub).'''
    return "Down"


@mcp.tool()
def computer_mouse_up(button: str = "left") -> str:
    '''Release (stub).'''
    return "Up"


@mcp.tool()
def computer_list_monitors() -> str:
    '''Monitors (stub).'''
    return "0: 1920x1080 primary"


@mcp.tool()
def computer_maximize_window(target: str = "") -> str:
    '''Maximise (stub).'''
    return "Maximized"


if __name__ == "__main__":
    mcp.run(transport="stdio")
