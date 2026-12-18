from __future__ import annotations
import re
from pathlib import Path

from core.errors import InvalidIdentifierError

_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def normalize_project_name(name: str) -> str:
    '''Turn a free-form project name into a safe project id (may be empty).'''
    return re.sub(r"[^a-z0-9_-]+", "_", name.strip().lower()).strip("_-")[:64]


def validate_project_id(project_id: str) -> str:
    '''Return project_id unchanged if it is a safe single path component.

    Project ids come from an AI agent via MCP tools and are joined into
    filesystem paths, so anything containing separators, ``..``, drive letters
    or reserved characters must be rejected rather than "cleaned".
    '''
    if not isinstance(project_id, str) or not _PROJECT_ID_RE.match(project_id):
        raise InvalidIdentifierError(
            f"Invalid project_id {project_id!r}: use 1-64 chars of a-z, 0-9, '_' or '-', "
            "starting with a letter or digit."
        )
    return project_id


def project_path(projects_dir: Path, project_id: str) -> Path:
    '''Resolve <projects_dir>/<project_id>, guaranteeing it stays inside projects_dir.'''
    pid = validate_project_id(project_id)
    base = Path(projects_dir).resolve()
    target = (base / pid).resolve()
    if base != target.parent:
        raise InvalidIdentifierError(f"project_id {project_id!r} escapes the projects directory.")
    return target
