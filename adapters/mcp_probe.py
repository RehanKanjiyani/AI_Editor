from __future__ import annotations
'''Probe an MCP stdio server with the OFFICIAL `mcp` client (an implementation independent of ours).

`probe_stdio_mcp()` starts the command, performs the real initialize handshake, lists tools and
optionally calls some, always terminating the child process. It works against the SDK v2 client
and the v1 client (same module paths).
'''
import asyncio
import base64
import os
from pathlib import Path
from typing import Any, Sequence


def _flatten_content(content: Sequence[Any], keep_images: bool) -> tuple[str, list[dict[str, Any]]]:
    texts: list[str] = []
    images: list[dict[str, Any]] = []
    for item in content or []:
        kind = getattr(item, "type", None)
        if kind == "text":
            texts.append(getattr(item, "text", ""))
        elif kind == "image":
            data = getattr(item, "data", "") or ""
            entry: dict[str, Any] = {"mime": getattr(item, "mimeType", None), "base64_chars": len(data)}
            if keep_images:
                entry["bytes"] = base64.b64decode(data) if data else b""
            images.append(entry)
        else:
            texts.append(f"<{kind} content>")
    return "\n".join(texts), images


async def _probe_async(command: list[str], env: dict[str, str] | None, cwd: str | Path | None,
                       calls: Sequence[tuple[str, dict[str, Any]]], keep_images: bool) -> dict[str, Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=command[0], args=list(command[1:]), env=env, cwd=cwd)
    out: dict[str, Any] = {"ok": False, "command": command, "server_info": None, "protocol_version": None,
                           "tools": [], "calls": [], "error": None}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            info = getattr(init, "serverInfo", None) or getattr(init, "server_info", None)
            out["server_info"] = {"name": getattr(info, "name", None), "version": getattr(info, "version", None)}
            out["protocol_version"] = str(getattr(init, "protocolVersion", None) or getattr(init, "protocol_version", None))
            listed = await session.list_tools()
            out["tools"] = [{"name": t.name, "description": t.description or "",
                             "input_schema": getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}}
                            for t in listed.tools]
            for name, args in calls:
                res = await session.call_tool(name, args)
                text, images = _flatten_content(getattr(res, "content", []), keep_images)
                out["calls"].append({"tool": name, "is_error": bool(getattr(res, "isError", False) or getattr(res, "is_error", False)),
                                     "text": text, "images": images,
                                     "structured": getattr(res, "structuredContent", None) or getattr(res, "structured_content", None)})
    out["ok"] = True
    return out


def probe_stdio_mcp(command: list[str], env: dict[str, str] | None = None, cwd: str | Path | None = None,
                    timeout: float = 45.0, calls: Sequence[tuple[str, dict[str, Any]]] = (),
                    keep_images: bool = False) -> dict[str, Any]:
    '''Run the handshake (+ optional tool calls). Never raises for server problems: returns ok=False + error.

    `env=None` lets the SDK build its default environment; pass a full dict (e.g. {**os.environ, ...})
    to control variables such as AIVE_WORKSPACE_DIR.
    '''
    try:
        return asyncio.run(asyncio.wait_for(_probe_async(command, env, cwd, calls, keep_images), timeout))
    except asyncio.TimeoutError:
        return {"ok": False, "command": command, "tools": [], "calls": [], "error": f"timed out after {timeout}s"}
    except FileNotFoundError as exc:
        return {"ok": False, "command": command, "tools": [], "calls": [], "error": f"command not found: {exc}"}
    except BaseException as exc:  # ExceptionGroup from anyio task groups, ImportError, protocol errors...
        return {"ok": False, "command": command, "tools": [], "calls": [], "error": f"{type(exc).__name__}: {exc}"}


def full_env(**overrides: str) -> dict[str, str]:
    return {**os.environ, **overrides}
