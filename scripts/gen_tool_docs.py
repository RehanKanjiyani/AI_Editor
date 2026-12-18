"""Regenerate docs/MCP_TOOLS.md from the live servers' tools/list output (so docs cannot drift from the code)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.mcp_probe import full_env, probe_stdio_mcp  # noqa: E402

SERVERS = [("media-tools", "media_tools_server.py"), ("workflow-tools", "workflow_tools_server.py"),
           ("analysis-tools", "analysis_tools_server.py")]


def _type(v: dict) -> str:
    if v.get("type"):
        return str(v["type"])
    parts = [x.get("type", "?") for x in v.get("anyOf", []) if isinstance(x, dict) and x.get("type") != "null"]
    return "/".join(parts) or "any"


def main() -> int:
    out = ["# MCP tools reference\n",
           "Generated from the live servers (`tools/list`) by `python scripts/gen_tool_docs.py`, so it matches the code. "
           "Every tool returns a JSON object; failures return `ok: false` with `error_type`, `error` and, where possible, a hint, "
           "not an exception trace. `computer-use` tools belong to the third-party backend and are not listed "
           "(see `docs/SETUP_WINDOWS.md`).\n"]
    for name, script in SERVERS:
        res = probe_stdio_mcp([sys.executable, str(ROOT / "mcp_servers" / script)], env=full_env(), cwd=ROOT, timeout=90)
        if not res.get("ok", True) or "tools" not in res:
            print(f"probe of {name} failed: {res}", file=sys.stderr)
            return 1
        out.append(f"\n## {name} ({len(res['tools'])} tools)\n")
        for t in res["tools"]:
            schema = t.get("input_schema") or {}
            props, req = schema.get("properties", {}), set(schema.get("required", []))
            out.append(f"### `{t['name']}`\n")
            out.append((t.get("description") or "(no description)").strip() + "\n")
            if props:
                out.append("| Parameter | Type | Required |\n|---|---|---|")
                out += [f"| `{k}` | {_type(v)} | {'yes' if k in req else 'no'} |" for k, v in props.items()]
                out.append("")
    (ROOT / "docs" / "MCP_TOOLS.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("wrote docs/MCP_TOOLS.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
