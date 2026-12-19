#!/usr/bin/env python3
'''System diagnostic: `python -m adapters.diagnose [--json] [--computer-use rwarx|open-computer-use]`.

Every check reports PASS / FAIL / WARN / SKIP with the evidence behind it. Exit code 1 if any FAIL.
The final line states plainly whether desktop control was VERIFIED on this machine; it is only
VERIFIED when the live checks (screenshot, window list, active window, wait, focus) all PASSED against a
real desktop. It does not test mouse clicks, drags, scrolling or typing: see docs/SETUP_WINDOWS.md,
"Acceptance test in CapCut".
'''
from __future__ import annotations
import argparse, importlib, json, platform, subprocess, sys, tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.desktop_control import BACKENDS, launch_command, run_live_check  # noqa: E402
from adapters.mcp_probe import full_env, probe_stdio_mcp  # noqa: E402
from core.capture import CaptureError, capture_to_file  # noqa: E402
from core.config import AppConfig  # noqa: E402

EXPECTED_TOOLS = {
    "media-tools": {"list_media_providers", "search_videos", "search_audio", "get_asset_info", "download_asset",
                    "list_workspace_assets", "verify_media_file"},
    "workflow-tools": {"environment_status", "init_edit_project", "list_edit_projects", "get_project_state",
                       "advance_workflow_stage", "capture_screen", "record_edit_operation", "verify_edit_operation",
                       "record_operation_recovery", "verify_ui_change", "begin_export_operation", "verify_export",
                       "audit_project_workspace"},
    "analysis-tools": {"analysis_status", "analyze_reference_video", "get_reference_profile", "index_footage", "get_footage_index",
                       "make_contact_sheet", "annotate_footage", "mark_shots_inspected", "get_annotation_coverage", "import_transcript", "transcribe_clip", "search_footage",
                       "select_clips", "build_edit_plan", "get_edit_plan", "validate_edit_plan", "revise_edit_plan",
                       "approve_edit_plan", "get_capcut_steps", "suggest_music", "evaluate_audio_asset", "add_music_to_plan",
                       "suggest_sfx_slots", "suggest_sfx", "add_sfx_to_plan", "critique_export", "apply_critique_corrections", "get_critique"},
}
SERVER_SCRIPTS = {"media-tools": "media_tools_server.py", "workflow-tools": "workflow_tools_server.py",
                  "analysis-tools": "analysis_tools_server.py"}
SAMPLE_CALLS = {"media-tools": "list_media_providers", "workflow-tools": "environment_status", "analysis-tools": "analysis_status"}


def _row(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def check_environment(cfg: AppConfig) -> list[dict[str, str]]:
    rows = []
    ok = sys.version_info >= (3, 10)
    rows.append(_row("python", "PASS" if ok else "FAIL", f"{platform.python_version()} on {platform.platform()}"))
    for mod in ("mcp", "pydantic", "requests", "PIL", "dotenv"):
        try:
            m = importlib.import_module(mod)
            try:
                from importlib.metadata import version
                v = version({"PIL": "pillow", "dotenv": "python-dotenv"}.get(mod, mod))
            except Exception:
                v = getattr(m, "__version__", "?")
            rows.append(_row(f"dep:{mod}", "PASS", v))
        except ImportError as exc:
            rows.append(_row(f"dep:{mod}", "FAIL" if mod != "dotenv" else "WARN", f"not installed ({exc}); pip install -r requirements.txt"))
    for tool, path in (("ffprobe", cfg.ffprobe_path), ("ffmpeg", cfg.ffmpeg_path)):
        if not path:
            rows.append(_row(tool, "WARN", f"not found: media validation is header-only and export verification will FAIL without ffprobe (set {tool.upper()}_PATH or add to PATH)"))
            continue
        try:
            out = subprocess.run([path, "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15).stdout.splitlines()[0]
            rows.append(_row(tool, "PASS", out))
        except Exception as exc:
            rows.append(_row(tool, "FAIL", f"{path} could not run: {exc}"))
    try:
        cfg.ensure_directories()
        with tempfile.NamedTemporaryFile(dir=cfg.workspace_dir, delete=True):
            pass
        rows.append(_row("workspace", "PASS", f"writable: {cfg.workspace_dir}"))
    except OSError as exc:
        rows.append(_row("workspace", "FAIL", f"{cfg.workspace_dir} not writable: {exc}"))
    keys = {"PEXELS_API_KEY": cfg.pexels_api_key, "PIXABAY_API_KEY": cfg.pixabay_api_key,
            "FREESOUND_API_KEY": cfg.freesound_api_key, "JAMENDO_CLIENT_ID": cfg.jamendo_client_id}
    have = [k for k, v in keys.items() if v]
    rows.append(_row("optional_api_keys", "PASS" if have else "WARN",
                     f"configured: {', '.join(have) or 'none'}. Optional: only needed to search/download stock media; "
                     "desktop control and editing work without them."))
    return rows


def check_servers(python: str) -> list[dict[str, str]]:
    rows = []
    with tempfile.TemporaryDirectory() as ws:
        env = full_env(AIVE_WORKSPACE_DIR=ws)
        for name, script in SERVER_SCRIPTS.items():
            res = probe_stdio_mcp([python, str(ROOT / "mcp_servers" / script)], env=env, timeout=60, calls=[(SAMPLE_CALLS[name], {})])
            if not res["ok"]:
                rows.append(_row(f"server:{name}", "FAIL", res.get("error") or "unknown error"))
                continue
            got = {t["name"] for t in res["tools"]}
            exp = EXPECTED_TOOLS[name]
            if got != exp:
                rows.append(_row(f"server:{name}", "FAIL", f"tool mismatch: missing {sorted(exp - got)}, unexpected {sorted(got - exp)}"))
                continue
            call = res["calls"][0]
            st = call["structured"] or {}
            ok = (not call["is_error"]) and (st.get("ok") is True or '"ok": true' in call["text"])
            backend = st.get("mcp_backend", "?")
            rows.append(_row(f"server:{name}", "PASS" if ok else "FAIL",
                             f"handshake OK ({res['protocol_version']}), {len(got)} tools, sample call {'ok' if ok else 'failed: ' + call['text'][:100]}"
                             + (f", backend={backend}" if name == "workflow-tools" else "")))
    return rows


def check_config_files(skip_desktop: bool = False) -> list[dict[str, str]]:
    rows = []
    mcp = ROOT / ".mcp.json"
    if mcp.is_file():
        try:
            servers = json.loads(mcp.read_text(encoding="utf-8")).get("mcpServers", {})
            want = {"media-tools", "workflow-tools", "analysis-tools"} | (set() if skip_desktop else {"computer-use"})
            rows.append(_row("claude:.mcp.json", "PASS" if want <= set(servers) else "FAIL",
                             f"servers: {sorted(servers)}" + ("" if want <= set(servers) else f" (missing {sorted(want - set(servers))})")))
        except ValueError as exc:
            rows.append(_row("claude:.mcp.json", "FAIL", f"invalid JSON: {exc}"))
    else:
        rows.append(_row("claude:.mcp.json", "WARN", "not generated yet: run python adapters/setup_agents.py --target claude"))
    oc = ROOT / "opencode.json"
    if oc.is_file():
        try:
            mcp_cfg = json.loads(oc.read_text(encoding="utf-8")).get("mcp", {})
            fmt = "v2 (mcp.servers)" if "servers" in mcp_cfg else "v1 (flat mcp.<name>)"
            rows.append(_row("opencode:opencode.json", "PASS", f"schema {fmt}"))
        except ValueError as exc:
            rows.append(_row("opencode:opencode.json", "FAIL", f"invalid JSON: {exc}"))
    skill = ROOT / ".claude" / "skills" / "capcut-editor" / "SKILL.md"
    rows.append(_row("skill:capcut-editor", "PASS" if skill.is_file() else "WARN",
                     str(skill) if skill.is_file() else "not linked into .claude/skills yet (setup_agents.py does this)"))
    return rows


def check_screen_capture(cfg: AppConfig) -> dict[str, str]:
    if sys.platform != "win32":
        return _row("capture_screen", "SKIP", f"verified path is Windows; this is {sys.platform}")
    try:
        with tempfile.TemporaryDirectory() as t:
            info = capture_to_file(Path(t), "diag")
        return _row("capture_screen", "FAIL" if info["appears_blank"] else "PASS",
                    f"{info['width']}x{info['height']}" + (" but blank (locked screen / minimised RDP?)" if info["appears_blank"] else ""))
    except CaptureError as exc:
        return _row("capture_screen", "FAIL", str(exc))


def run(args: argparse.Namespace) -> dict[str, Any]:
    cfg = AppConfig.from_env(project_root=ROOT)
    skip = bool(getattr(args, "skip_desktop", False))
    rows = check_environment(cfg) + check_servers(args.python) + check_config_files(skip)
    if skip:
        # -SkipDesktop: the desktop backend was intentionally not installed. Nothing desktop-related is run,
        # nothing fails because of it, and desktop control is reported as not set up (never as verified).
        rows.append(_row("desktop", "SKIP", "skipped by request (--skip-desktop): backend not installed, no desktop checks run"))
        return {"checks": rows, "desktop_control_verified": False, "desktop_skipped": True, "backend": args.backend,
                "backend_evidence": "desktop checks skipped by request"}
    rows.append(check_screen_capture(cfg))
    cu_cmd = args.computer_use_cmd or launch_command(args.backend, args.python)
    live = run_live_check(args.backend, cu_cmd, window_hint=args.window, force=args.force_live)
    for c in live["checks"]:
        rows.append(_row(f"desktop:{c['name']}", c["status"], c["detail"]))
    return {"checks": rows, "desktop_control_verified": live["desktop_control_verified"], "desktop_skipped": False,
            "backend": args.backend, "backend_evidence": BACKENDS[args.backend]["evidence"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--computer-use", choices=sorted(BACKENDS), default="rwarx", dest="backend")
    ap.add_argument("--window", default="CapCut", help="window title substring to look for (default CapCut)")
    ap.add_argument("--force-live", action="store_true", help="attempt live desktop checks even on an unsupported platform")
    ap.add_argument("--skip-desktop", action="store_true",
                    help="run no desktop-control or screen-capture checks (use when the backend was intentionally not installed)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--computer-use-cmd", nargs=argparse.REMAINDER, default=None,
                    help="override the launch command; MUST BE THE LAST OPTION (everything after it is the command)")
    args = ap.parse_args(argv)
    result = run(args)
    failed = [c for c in result["checks"] if c["status"] == "FAIL"]
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for c in result["checks"]:
            print(f"[{c['status']:<4}] {c['name']:<28} {c['detail']}")
        print()
        print(f"Backend evidence: {result['backend_evidence']}")
        print(f"FAILED checks: {len(failed)}")
        if result.get("desktop_skipped"):
            print("Desktop control: SKIPPED by request (not installed, not verified). Editing CapCut requires it.")
        else:
            print("Desktop control: " + ("VERIFIED on this machine (read-only live checks passed; click/drag/type NOT tested by this tool)."
                                         if result["desktop_control_verified"]
                                         else "NOT VERIFIED on this machine."))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
