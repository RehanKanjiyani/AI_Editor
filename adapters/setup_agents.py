#!/usr/bin/env python3
'''Generate MCP configuration for Claude Code (`.mcp.json`) and/or OpenCode (`opencode.json`), link the
CapCut skill, and probe the desktop-control server.

The two formats are DIFFERENT and are produced by separate functions; never copy one into the other:

* Claude Code  .mcp.json:   {"mcpServers": {name: {"type": "stdio", "command": str, "args": [...], "env": {...}}}}
* OpenCode (current, "V2") opencode.json: {"mcp": {"servers": {name: {"type": "local", "command": [argv...],
  "environment": {...}, "disabled": bool, "codemode": bool}}}}   (verified against opencode.ai/docs/mcp-servers)
* OpenCode legacy ("V1") opencode.json: {"mcp": {name: {"type": "local", "command": [argv...], "enabled": bool}}}
'''
from __future__ import annotations
import argparse, json, os, shutil, sys
from pathlib import Path, PureWindowsPath
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.desktop_control import BACKENDS, launch_command  # noqa: E402
from adapters.mcp_probe import probe_stdio_mcp  # noqa: E402

OPENCODE_SCHEMA_URL = "https://opencode.ai/config.json"


def server_commands(python: str, cu_cmd: list[str] | None) -> dict[str, list[str]]:
    '''argv for each MCP server (absolute script paths, so spaces in the path are fine).
    cu_cmd=None means desktop control is intentionally not installed (-SkipDesktop): no computer-use entry.'''
    cmds = {
        "media-tools": [python, str(ROOT / "mcp_servers" / "media_tools_server.py")],
        "workflow-tools": [python, str(ROOT / "mcp_servers" / "workflow_tools_server.py")],
        "analysis-tools": [python, str(ROOT / "mcp_servers" / "analysis_tools_server.py")],
    }
    if cu_cmd:
        cmds["computer-use"] = list(cu_cmd)
    return cmds


def build_claude_config(python: str, cu_cmd: list[str] | None, platform: str = sys.platform) -> dict[str, Any]:
    servers: dict[str, Any] = {}
    for name, argv in server_commands(python, cu_cmd).items():
        argv = list(argv)
        # On native Windows, npm/npx are .cmd shims that cannot be spawned directly; wrap them in cmd /c.
        # (Python-based servers need no wrapper. This wrapper is a standard workaround but has not been
        # verified against Claude Code's docs by this project.)
        if platform == "win32" and PureWindowsPath(argv[0]).stem.lower() == "npx":
            argv = ["cmd", "/c", *argv]
        servers[name] = {"type": "stdio", "command": argv[0], "args": argv[1:]}
    return {"mcpServers": servers}


def build_opencode_config(python: str, cu_cmd: list[str] | None, schema: str = "v2") -> dict[str, Any]:
    cmds = server_commands(python, cu_cmd)
    if schema == "v2":
        servers = {n: {"type": "local", "command": argv, "codemode": False} for n, argv in cmds.items()}
        # codemode=false: expose tools directly. Screenshot tools return images, which must reach the model
        # as tool results rather than through code execution.
        return {"$schema": OPENCODE_SCHEMA_URL, "mcp": {"servers": servers}}
    if schema == "v1":
        return {"$schema": OPENCODE_SCHEMA_URL,
                "mcp": {n: {"type": "local", "command": argv, "enabled": True} for n, argv in cmds.items()}}
    raise ValueError(f"unknown OpenCode schema {schema!r} (use v2 or v1)")


def link_skill(target_rel: str) -> str:
    '''Expose skills/capcut-editor at target_rel (symlink; copy if symlinks are not permitted, e.g. Windows
    without Developer Mode). A copy goes stale when SKILL.md changes: re-run this script to refresh it.'''
    src = ROOT / "skills" / "capcut-editor"
    dst = ROOT / target_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink():
        dst.unlink()
    elif dst.exists():
        shutil.rmtree(dst)
    try:
        dst.symlink_to(os.path.relpath(src, dst.parent), target_is_directory=True)
        return f"symlinked {dst} -> {os.path.relpath(src, dst.parent)}"
    except (OSError, NotImplementedError):
        shutil.copytree(src, dst)
        return f"copied {dst} (symlink not permitted; re-run to refresh after editing SKILL.md)"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Wire AI-Video-Editor for Claude Code and/or OpenCode.")
    p.add_argument("--target", choices=["claude", "opencode", "both", "probe"], default="both")
    p.add_argument("--python", default=sys.executable, help="Python used to run the MCP servers (default: this one)")
    p.add_argument("--computer-use", choices=sorted(BACKENDS), default="rwarx", dest="backend")
    p.add_argument("--computer-use-cmd", nargs=argparse.REMAINDER, default=None,
                   help="override the launch command; MUST BE THE LAST OPTION, everything after it is the command, "
                        "e.g. --computer-use-cmd C:\\venv\\Scripts\\python.exe -m opencode_computer_use")
    p.add_argument("--no-computer-use", action="store_true",
                   help="do not register the computer-use server (desktop backend intentionally not installed)")
    p.add_argument("--opencode-schema", choices=["v2", "v1"], default="v2",
                   help="v2 = mcp.servers (current docs); v1 = legacy flat mcp.<name>")
    p.add_argument("--no-skill-link", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="print the config instead of writing files")
    args = p.parse_args(argv)
    cu = None if args.no_computer_use else (args.computer_use_cmd or launch_command(args.backend, args.python))

    if args.target == "probe":
        if cu is None:
            print("--no-computer-use given: nothing to probe.")
            return 0
        res = probe_stdio_mcp(cu, timeout=60)
        print(json.dumps({k: v for k, v in res.items() if k != "calls"}, indent=2))
        return 0 if res["ok"] else 1

    if args.target in ("claude", "both"):
        cfg = build_claude_config(args.python, cu)
        if args.dry_run:
            print(".mcp.json:\n" + json.dumps(cfg, indent=2))
        else:
            (ROOT / ".mcp.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            print("Wrote .mcp.json")
    if args.target in ("opencode", "both"):
        cfg = build_opencode_config(args.python, cu, args.opencode_schema)
        if args.dry_run:
            print("opencode.json:\n" + json.dumps(cfg, indent=2))
        else:
            (ROOT / "opencode.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            print(f"Wrote opencode.json (schema {args.opencode_schema})")
    if not args.dry_run and not args.no_skill_link:
        # OpenCode also reads .claude/skills, so for "both" a second link would register the skill twice.
        if args.target in ("claude", "both"):
            print(link_skill(".claude/skills/capcut-editor"))
        else:
            print(link_skill(".opencode/skills/capcut-editor"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
