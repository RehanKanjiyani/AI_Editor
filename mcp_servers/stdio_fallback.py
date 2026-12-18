from __future__ import annotations
import inspect, json, os, sys, typing
from typing import Any, Callable

from pydantic import TypeAdapter, ValidationError

from core.errors import ConfigurationError

# Protocol revisions this fallback server can speak, newest first. The server echoes
# the client's requested version when supported, otherwise answers with the newest.
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

_BACKEND = "unset"


def mcp_backend() -> str:
    '''Which implementation create_mcp_server() chose: mcpserver (SDK v2), fastmcp (SDK v1) or fallback.'''
    return _BACKEND


def _jsonable_default(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


class FallbackMCPServer:
    '''Minimal JSON-RPC 2.0 stdio MCP server, used ONLY when the official `mcp` SDK is not installed.

    It builds real JSON Schemas from the tools' type hints (pydantic), validates/coerces
    arguments against them, negotiates the protocol version, answers `ping`, survives
    malformed input, and forces UTF-8 / "\\n" framing on stdio (Windows would otherwise use
    the locale codec and "\\r\\n").
    '''

    def __init__(self, name: str, instructions: str = "") -> None:
        self.name, self.instructions = name, instructions
        self._tools: dict[str, dict[str, Any]] = {}

    def tool(self, name: str | None = None, **_ignored: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def dec(fn: Callable[..., Any]) -> Callable[..., Any]:
            tname = name or fn.__name__
            sig = inspect.signature(fn)
            try:
                hints = typing.get_type_hints(fn)
            except Exception:
                hints = {}
            props: dict[str, Any] = {}
            req: list[str] = []
            adapters: dict[str, TypeAdapter[Any]] = {}
            for p_name, p in sig.parameters.items():
                ad: TypeAdapter[Any] = TypeAdapter(hints.get(p_name, Any))
                schema = ad.json_schema()
                schema.pop("title", None)
                if p.default is inspect.Parameter.empty:
                    req.append(p_name)
                elif p.default is not None:
                    schema["default"] = _jsonable_default(p.default)
                props[p_name] = schema
                adapters[p_name] = ad
            self._tools[tname] = {
                "name": tname,
                "description": (inspect.getdoc(fn) or "").strip(),
                "inputSchema": {"type": "object", "properties": props, "required": req},
                "fn": fn, "adapters": adapters,
            }
            return fn
        return dec

    # ------------------------------------------------------------------ protocol
    @staticmethod
    def _err(rid: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}

    @staticmethod
    def _tool_result(rid: Any, payload: Any, is_error: bool) -> dict[str, Any]:
        text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, default=str)
        result: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
        if isinstance(payload, dict) and not is_error:
            result["structuredContent"] = json.loads(json.dumps(payload, default=str))
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def _call_tool(self, rid: Any, params: dict[str, Any]) -> dict[str, Any]:
        tn = params.get("name")
        tool = self._tools.get(tn)
        if tool is None:
            return self._err(rid, -32602, f"Unknown tool: {tn}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return self._err(rid, -32602, "'arguments' must be an object.")
        props = tool["inputSchema"]["properties"]
        unknown = sorted(set(args) - set(props))
        if unknown:
            return self._tool_result(rid, {"error": f"Unknown argument(s): {unknown}. Allowed: {sorted(props)}"}, True)
        missing = [r for r in tool["inputSchema"]["required"] if r not in args]
        if missing:
            return self._tool_result(rid, {"error": f"Missing required argument(s): {missing}"}, True)
        kwargs: dict[str, Any] = {}
        for k, v in args.items():
            try:
                kwargs[k] = tool["adapters"][k].validate_python(v)
            except ValidationError as exc:
                msg = "; ".join(f"{e['msg']}" for e in exc.errors())
                return self._tool_result(rid, {"error": f"Invalid value for '{k}': {msg}"}, True)
        try:
            return self._tool_result(rid, tool["fn"](**kwargs), False)
        except Exception as exc:  # a tool must never take the server down
            print(f"[{self.name}] tool {tn} raised {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return self._tool_result(rid, {"error": f"{type(exc).__name__}: {exc}"}, True)

    def handle(self, req: Any) -> dict[str, Any] | None:
        if not isinstance(req, dict) or not isinstance(req.get("method"), str):
            return self._err(req.get("id") if isinstance(req, dict) else None, -32600, "Invalid Request")
        method, rid, params = req["method"], req.get("id"), req.get("params") or {}
        is_notification = "id" not in req
        if method.startswith("notifications/"):
            return None
        if method == "initialize":
            wanted = params.get("protocolVersion")
            version = wanted if wanted in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            result: dict[str, Any] = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                      "serverInfo": {"name": self.name, "version": "0.2.0"}}
            if self.instructions:
                result["instructions"] = self.instructions
            return {"jsonrpc": "2.0", "id": rid, "result": result}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": rid, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [
                {k: v for k, v in m.items() if k in ("name", "description", "inputSchema")} for m in self._tools.values()]}}
        if method == "tools/call":
            return self._call_tool(rid, params)
        if is_notification:
            return None
        return self._err(rid, -32601, f"Method not found: {method}")

    def run(self, transport: str = "stdio") -> None:
        if transport != "stdio":
            raise ConfigurationError("FallbackMCPServer supports only the stdio transport.")
        try:
            sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
        for raw in sys.stdin:
            if not raw.strip():
                continue
            try:
                resp = self.handle(json.loads(raw))
            except json.JSONDecodeError:
                resp = self._err(None, -32700, "Parse error")
            except Exception as exc:
                print(f"[{self.name}] internal error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                resp = self._err(None, -32603, "Internal error")
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()


def create_mcp_server(name: str, instructions: str = "") -> Any:
    '''Create the MCP server object, preferring the official SDK.

    Order: SDK v2 `MCPServer`, SDK v1 `FastMCP`, then the built-in fallback. The choice is
    never silent: it is logged to stderr, and AIVE_MCP_BACKEND=mcpserver|fastmcp|fallback
    forces one (failing loudly if it is unavailable) so setups are reproducible.
    '''
    global _BACKEND
    from core.config import load_env
    load_env()  # honour AIVE_MCP_BACKEND from .env; this runs at import time, before AppConfig loads it
    forced = os.environ.get("AIVE_MCP_BACKEND", "").strip().lower()
    if forced not in ("", "auto", "mcpserver", "fastmcp", "fallback"):
        raise ConfigurationError(f"AIVE_MCP_BACKEND={forced!r} is not one of auto|mcpserver|fastmcp|fallback.")

    errors: list[str] = []
    if forced in ("", "auto", "mcpserver"):
        try:
            from mcp.server.mcpserver import MCPServer  # type: ignore  # mcp >= 2
            _BACKEND = "mcpserver"
            return MCPServer(name, instructions=instructions)
        except ImportError as exc:
            errors.append(f"mcpserver: {exc}")
    if forced in ("", "auto", "fastmcp"):
        try:
            from mcp.server.fastmcp import FastMCP  # type: ignore  # mcp 1.x
            _BACKEND = "fastmcp"
            return FastMCP(name=name, instructions=instructions)
        except ImportError as exc:
            errors.append(f"fastmcp: {exc}")
    if forced in ("mcpserver", "fastmcp"):
        raise ConfigurationError(f"Requested MCP backend '{forced}' is unavailable ({'; '.join(errors)}).")
    if forced != "fallback":
        print(f"[{name}] WARNING: official mcp SDK not usable ({'; '.join(errors)}); "
              "using built-in fallback server. Install `mcp` for full protocol support.", file=sys.stderr, flush=True)
    _BACKEND = "fallback"
    return FallbackMCPServer(name=name, instructions=instructions)
