"""Write scope for agent-generated files.

Agents may only create test modules inside the generated-tests directory. Paths
that escape it (absolute paths, ``..``, symlinks) are refused, and so are files
that would change how pytest itself behaves (conftest.py, pytest.ini, …), since
those could switch off the sandbox plugin or override its fixtures.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from proofline.guardrails import PolicyViolation

FORBIDDEN_NAMES = frozenset(
    {"conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", "sitecustomize.py"}
)
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
ALLOWED_SUFFIXES = frozenset({".py", ".json", ".txt"})
MAX_FILE_BYTES = 256 * 1024


class WriteScopeError(PolicyViolation):
    pass


def resolve_in_scope(root: Path, relative: str) -> Path:
    """Return the absolute path for ``relative`` under ``root`` or raise WriteScopeError."""
    candidate = PurePosixPath(relative.replace("\\", "/"))
    if candidate.is_absolute() or not candidate.parts:
        raise WriteScopeError(f"path must be relative to the generated tests folder: {relative!r}")
    for part in candidate.parts:
        if part in {"..", "."} or not _SEGMENT.match(part):
            raise WriteScopeError(f"illegal path segment {part!r} in {relative!r}")
    if candidate.name in FORBIDDEN_NAMES:
        raise WriteScopeError(f"{candidate.name} may not be generated (it configures pytest)")
    if candidate.suffix not in ALLOWED_SUFFIXES:
        raise WriteScopeError(f"file type {candidate.suffix or '(none)'} is not allowed")

    root_resolved = root.resolve()
    unresolved = root_resolved / Path(*candidate.parts)
    if unresolved.is_symlink():
        raise WriteScopeError(f"{relative!r} is a symlink")
    target = unresolved.resolve()
    if not target.is_relative_to(root_resolved):  # catches symlinked folders
        raise WriteScopeError(f"{relative!r} resolves outside {root}")
    return target


def write_in_scope(root: Path, relative: str, content: str) -> Path:
    data = content.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise WriteScopeError(f"{relative!r} is larger than {MAX_FILE_BYTES // 1024} KB")
    target = resolve_in_scope(root, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target
