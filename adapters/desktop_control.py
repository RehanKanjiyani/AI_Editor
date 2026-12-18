from __future__ import annotations
'''Desktop-control (computer-use) backends: what we know about them, how to launch them, and how to
check that a running one actually provides the capabilities this project needs.

Nothing here claims a backend "works": `capability_report` only compares the tool names a live
server advertises with the capability map, and `run_live_check` performs read-only checks against the
real desktop (it clicks nothing). Both report evidence, not assumptions.
'''
import io
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Sequence

from PIL import Image, ImageStat

from adapters.mcp_probe import probe_stdio_mcp

# Capabilities the project requires from ANY backend (see AGENTS.md / SKILL.md).
REQUIRED_CAPABILITIES: dict[str, str] = {
    "screenshot": "capture the screen as an image",
    "active_window": "identify the active window",
    "focus_window": "focus a window by title",
    "mouse_click": "move the mouse and click",
    "double_click": "double-click (open items, select clips)",
    "mouse_move": "move the pointer without clicking (calibration, hover, manual drag)",
    "mouse_position": "read the pointer position (calibration against what the screenshot shows)",
    "mouse_drag": "one-shot press, drag and release (timeline edits)",
    "mouse_down": "press and hold a button (manual drag fallback)",
    "mouse_up": "release a button (manual drag fallback)",
    "list_windows": "enumerate windows (find CapCut)",
    "list_monitors": "enumerate monitors (calibration on multi-monitor setups)",
    "maximize_window": "maximise CapCut so layout is stable",
    "scroll": "scroll at a position",
    "key_shortcut": "press keys and shortcuts",
    "type_text": "type text",
    "wait": "wait / pause for the UI to settle",
}
OPTIONAL_CAPABILITIES: dict[str, str] = {
    "wait_for_window": "wait until a window appears",
    "restore_window": "restore a maximised window",
    "find_text": "OCR: locate text on screen (needs the optional OCR extra)",
    "click_text": "OCR: click text found on screen (needs the optional OCR extra)",
    "wait_for_text": "OCR: wait until text appears (needs the optional OCR extra)",
}

RWARX_COMMIT = "846ecfe697f5f1c132019ecc9fcd34a8f4e2f54f"

BACKENDS: dict[str, dict[str, Any]] = {
    "rwarx": {
        "label": "rwarx/opencode-computer-use (Python, Windows)",
        "platforms": ("win32",),
        "pip_spec": f"opencode-computer-use[ocr,uia] @ git+https://github.com/rwarx/opencode-computer-use@{RWARX_COMMIT}",
        "import_name": "opencode_computer_use",
        "tools": {
            "screenshot": ["computer_screenshot"],
            "list_windows": ["computer_list_windows"],
            "active_window": ["computer_get_active_window"],
            "focus_window": ["computer_focus_window"],
            "mouse_click": ["computer_mouse_click"],
            "double_click": ["computer_mouse_double_click"],
            "mouse_move": ["computer_mouse_move"],
            "mouse_position": ["computer_mouse_position"],
            "mouse_drag": ["computer_mouse_drag"],
            "mouse_down": ["computer_mouse_down"],
            "mouse_up": ["computer_mouse_up"],
            "list_monitors": ["computer_list_monitors"],
            "maximize_window": ["computer_maximize_window"],
            "restore_window": ["computer_restore_window"],
            "find_text": ["computer_find_text"],
            "click_text": ["computer_click_text"],
            "wait_for_text": ["computer_wait_for_text"],
            "scroll": ["computer_mouse_scroll"],
            "key_shortcut": ["computer_hotkey", "computer_key"],
            "type_text": ["computer_type"],
            "wait": ["computer_wait"],
            "wait_for_window": ["computer_wait_for_window"],
        },
        # Tool failures are returned as ordinary text, NOT as MCP isError.
        "error_prefixes": ("ERROR (", "ERROR:"),
        "evidence": ("Tool names and signatures read from source at the pinned commit (36 tools); source audited "
                     "for subprocess/network/exec use (none found). Cannot import on Linux (ctypes.windll), so its "
                     "runtime behaviour on Windows has NOT been exercised by this project."),
    },
    "open-computer-use": {
        "label": "open-computer-use (npm, cross-platform)",
        "platforms": ("win32", "darwin", "linux"),
        "npm_spec": "open-computer-use@1.1.7",
        "tools": {
            "screenshot": ["get_app_state"],  # app accessibility tree + screenshot, scoped to one app
            "list_windows": ["list_apps"],
            "mouse_click": ["click"],
            "mouse_drag": ["drag"],
            "scroll": ["scroll"],
            "key_shortcut": ["press_key"],
            "type_text": ["type_text"],
        },
        "error_prefixes": ("ERROR",),
        "evidence": ("Tool list obtained by installing v1.1.7 and calling tools/list on Linux: click, drag, get_app_state, "
                     "list_apps, perform_secondary_action, press_key, scroll, set_value, type_text. It advertises no "
                     "wait tool, no active-window tool and no focus-window tool, so it does not meet the required set."),
    },
}


def launch_command(backend: str, python: str | None = None) -> list[str]:
    '''Command (argv) that starts the chosen backend as an MCP stdio server.'''
    if backend == "rwarx":
        return [python or sys.executable, "-m", "opencode_computer_use"]
    if backend == "open-computer-use":
        npx = shutil.which("npx") or "npx"
        return [npx, "-y", BACKENDS[backend]["npm_spec"], "mcp"]
    raise KeyError(f"Unknown backend {backend!r}; choose one of {sorted(BACKENDS)}")


def capability_report(backend: str, tool_names: Sequence[str]) -> dict[str, Any]:
    '''Compare advertised tool names with the capability map. Pure function (unit-testable).'''
    spec = BACKENDS[backend]["tools"]
    names = set(tool_names)
    present: dict[str, list[str]] = {}
    missing_required: list[str] = []
    missing_optional: list[str] = []
    for cap in (*REQUIRED_CAPABILITIES, *OPTIONAL_CAPABILITIES):
        found = [t for t in spec.get(cap, []) if t in names]
        if found:
            present[cap] = found
        elif cap in REQUIRED_CAPABILITIES:
            missing_required.append(cap)
        else:
            missing_optional.append(cap)
    # A drag needs either the one-shot tool or the whole manual sequence; the skill relies on BOTH
    # (one-shot first, manual down/move/up as the documented fallback), so report each separately.
    known = {t for ts in spec.values() for t in ts}
    return {"backend": backend, "present": present, "missing_required": missing_required,
            "missing_optional": missing_optional, "meets_requirements": not missing_required,
            "tool_count": len(names), "other_tools": sorted(names - known)}


def is_error_text(backend: str, text: str) -> bool:
    return text.lstrip().startswith(tuple(BACKENDS[backend]["error_prefixes"]))


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def run_live_check(backend: str, command: list[str], window_hint: str = "CapCut", env: dict[str, str] | None = None,
                   force: bool = False, timeout: float = 90.0) -> dict[str, Any]:
    '''Read-only checks against the real desktop: handshake, capability map, screenshot, window list,
    active window, wait, and focusing the target window. It never clicks, types or drags.

    On a platform the backend does not support the live part is SKIPPED (unless force=True), never faked.
    '''
    spec = BACKENDS[backend]
    checks: list[dict[str, str]] = []
    supported = sys.platform in spec["platforms"]
    tools = spec["tools"]
    # Which tools to call is derived from the capability map, so a backend without them yields FAIL/SKIP.
    shot, lw, aw, fw, wt, mp = (tools.get(k, [None])[0] for k in
                                ("screenshot", "list_windows", "active_window", "focus_window", "wait", "mouse_position"))

    calls: list[tuple[str, dict[str, Any]]] = []
    if supported or force:
        if shot:
            calls.append((shot, {} if backend == "rwarx" else {"app": window_hint}))
        if lw:
            calls.append((lw, {}))
        if aw:
            calls.append((aw, {}))
        if wt:
            calls.append((wt, {"seconds": 0.2}))
        if mp:
            calls.append((mp, {}))  # read-only pointer query; moves nothing
    res = probe_stdio_mcp(command, env=env, calls=calls, timeout=timeout, keep_images=True)
    if not res["ok"] and not (supported or force):
        checks.append(_check("handshake", "SKIP",
                             f"backend supports {spec['platforms']}, this is {sys.platform}; server not startable here ({res.get('error')})"))
        return {"backend": backend, "checks": checks, "capabilities": None, "desktop_control_verified": False}
    if not res["ok"]:
        checks.append(_check("handshake", "FAIL", f"could not start/handshake: {res.get('error')}"))
        return {"backend": backend, "checks": checks, "capabilities": None, "desktop_control_verified": False}
    checks.append(_check("handshake", "PASS", f"{res['server_info']} protocol {res['protocol_version']}; {len(res['tools'])} tools"))
    caps = capability_report(backend, [t["name"] for t in res["tools"]])
    checks.append(_check("capabilities", "PASS" if caps["meets_requirements"] else "FAIL",
                         "all required capabilities advertised" if caps["meets_requirements"]
                         else f"missing required: {', '.join(caps['missing_required'])}"))
    if not (supported or force):
        for n in ("screenshot", "window_list", "active_window", "wait", "mouse_position", "focus_window"):
            checks.append(_check(n, "SKIP", f"backend supports {spec['platforms']}, this is {sys.platform}; needs a real desktop"))
        return {"backend": backend, "checks": checks, "capabilities": caps, "desktop_control_verified": False}

    by_tool = {c["tool"]: c for c in res["calls"]}

    def text_of(tool: str | None) -> tuple[str, bool]:
        c = by_tool.get(tool or "")
        if not c:
            return "", False
        return c["text"], (c["is_error"] or is_error_text(backend, c["text"]))

    # screenshot: must return a decodable, non-blank image
    c = by_tool.get(shot or "")
    if not c:
        checks.append(_check("screenshot", "FAIL", "no screenshot tool available"))
    elif c["is_error"] or is_error_text(backend, c["text"]):
        checks.append(_check("screenshot", "FAIL", f"tool reported an error: {c['text'][:160]}"))
    elif not c["images"] or not c["images"][0].get("bytes"):
        checks.append(_check("screenshot", "FAIL", "tool returned no image content"))
    else:
        try:
            with Image.open(io.BytesIO(c["images"][0]["bytes"])) as im:
                im = im.convert("L")
                sd = ImageStat.Stat(im).stddev[0]
                size = im.size
            checks.append(_check("screenshot", "FAIL" if sd < 1.0 else "PASS",
                                 f"{size[0]}x{size[1]} image, brightness stddev {sd:.1f}"
                                 + (" (blank: locked/black screen?)" if sd < 1.0 else "")))
        except Exception as exc:
            checks.append(_check("screenshot", "FAIL", f"image did not decode: {exc}"))

    t, err = text_of(lw)
    if not lw:
        checks.append(_check("window_list", "SKIP", "backend has no window-list tool"))
    elif err:
        checks.append(_check("window_list", "FAIL", t[:160]))
    elif window_hint.lower() in t.lower():
        checks.append(_check("window_list", "PASS", f"a window matching '{window_hint}' is listed"))
    else:
        checks.append(_check("window_list", "FAIL", f"no window matching '{window_hint}' listed; start {window_hint} and retry"))

    t, err = text_of(aw)
    checks.append(_check("active_window", "FAIL" if (err or not aw) else "PASS",
                         t[:160] if aw else "no active-window tool"))
    t, err = text_of(wt)
    checks.append(_check("wait", "FAIL" if (err or not wt) else "PASS", t[:120] if wt else "no wait tool"))
    t, err = text_of(mp)
    has_xy = bool(re.search(r"-?\d+\D+-?\d+", t))
    if not mp:
        checks.append(_check("mouse_position", "FAIL", "no mouse-position tool: pointer calibration is impossible"))
    elif err:
        checks.append(_check("mouse_position", "FAIL", t[:160]))
    elif not has_xy:
        checks.append(_check("mouse_position", "FAIL", f"response has no coordinates: {t[:120]!r}"))
    else:
        checks.append(_check("mouse_position", "PASS", t[:120]))

    # focus: separate call, only if the window exists (harmless: no click/typing)
    if fw and any(c["name"] == "window_list" and c["status"] == "PASS" for c in checks):
        r2 = probe_stdio_mcp(command, env=env, timeout=timeout,
                             calls=[(fw, {"target": window_hint}), (aw, {})] if aw else [(fw, {"target": window_hint})])
        if not r2["ok"]:
            checks.append(_check("focus_window", "FAIL", f"second session failed: {r2.get('error')}"))
        else:
            cf = r2["calls"][0]
            active = r2["calls"][1]["text"] if len(r2["calls"]) > 1 else ""
            bad = cf["is_error"] or is_error_text(backend, cf["text"])
            ok = (not bad) and window_hint.lower() in active.lower()
            checks.append(_check("focus_window", "PASS" if ok else "FAIL",
                                 f"after focusing: {active[:140] or cf['text'][:140]}"))
    else:
        checks.append(_check("focus_window", "SKIP", "target window not listed or no focus tool"))

    verified = all(c["status"] == "PASS" for c in checks if c["name"] in
                   ("handshake", "capabilities", "screenshot", "window_list", "active_window", "wait",
                      "mouse_position", "focus_window"))
    return {"backend": backend, "checks": checks, "capabilities": caps, "desktop_control_verified": verified}


def skill_tool_references(skill_path: str | Path) -> set[str]:
    '''Every `computer_*` tool name the CapCut skill mentions (used to keep the skill and the capability
    map in agreement; see tests).'''
    text = Path(skill_path).read_text(encoding="utf-8")
    return set(re.findall(r"\bcomputer_[a-z_]*[a-z]\b", text))
