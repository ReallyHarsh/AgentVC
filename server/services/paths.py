"""Path normalization and overlap rules (README section 6.2 and 6.3).

Pure functions with no server dependencies, so the CLI and MCP shim reuse them.
"""

from __future__ import annotations

import re

_GLOB_CHARS = re.compile(r"[*?\[\]]")
_MAX_PATH_LEN = 1024


class InvalidPath(ValueError):
    """Raised for absolute paths, `..` segments, globs or empty paths."""


def normalize_path(raw: str) -> str:
    """Return a repo-relative POSIX path. Directory prefixes keep a trailing `/`."""
    if not isinstance(raw, str):
        raise InvalidPath("path must be a string")
    path = raw.strip().replace("\\", "/")
    if not path:
        raise InvalidPath("empty path")
    if len(path) > _MAX_PATH_LEN:
        raise InvalidPath("path too long")
    if "\x00" in path:
        raise InvalidPath("path contains a NUL byte")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise InvalidPath(f"absolute paths are not allowed: {raw!r}")
    if _GLOB_CHARS.search(path):
        raise InvalidPath(f"globs must be expanded by the client before sending: {raw!r}")
    is_dir = path.endswith("/")
    segments = [s for s in path.split("/") if s not in ("", ".")]
    if not segments:
        raise InvalidPath(f"path refers to the repository root: {raw!r}")
    if any(s == ".." for s in segments):
        raise InvalidPath(f"'..' segments are not allowed: {raw!r}")
    normalized = "/".join(segments)
    return normalized + "/" if is_dir else normalized


def is_dir_prefix(path: str) -> bool:
    return path.endswith("/")


def overlaps(a: str, b: str) -> bool:
    """`a` overlaps `b` if equal, or either is a directory prefix of the other."""
    if a == b:
        return True
    if is_dir_prefix(a) and b.startswith(a):
        return True
    if is_dir_prefix(b) and a.startswith(b):
        return True
    return False


def covers(claim_path: str, file_path: str) -> bool:
    """True if a claimed path (file or directory prefix) covers a concrete file."""
    return claim_path == file_path or (is_dir_prefix(claim_path) and file_path.startswith(claim_path))
