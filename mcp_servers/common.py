from __future__ import annotations
import functools, sys
from typing import Any, Callable

from core.errors import AIVEError


def guarded(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    '''Turn any exception inside an MCP tool into a structured {"ok": False, ...} result.

    Keeps the original signature/annotations (functools.wraps) so the MCP SDK still builds the
    correct input schema from them. Unexpected exceptions are logged with a traceback to
    stderr (stdout carries the protocol and must stay clean).
    '''
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except (AIVEError, ValueError) as exc:  # includes pydantic.ValidationError
            return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
        except Exception as exc:
            import traceback
            print(f"[{fn.__name__}] unexpected {type(exc).__name__}: {exc}\n{traceback.format_exc()}",
                  file=sys.stderr, flush=True)
            return {"ok": False, "error": f"Unexpected {type(exc).__name__}: {exc}", "error_type": type(exc).__name__}
    return wrapper
