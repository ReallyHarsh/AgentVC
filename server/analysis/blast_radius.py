"""Blast radius of an interface contract (README 7.2).

Python files are parsed with `ast` (never executed); other files use `git grep -w`.
The result is a heuristic based on name matching: "likely impact", not a guarantee.
"""

from __future__ import annotations

import ast
import logging
import posixpath
import re

from server.gitmirror import GitError, GitMirror

log = logging.getLogger("avcs.blast")

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ROUTE = re.compile(r"(/[^\s'\"]*)")


def symbol_name(target: str) -> str | None:
    """`app.auth.get_current_user(token) -> User` gives `get_current_user`."""
    head = target.strip().split("(", 1)[0].split(" ", 1)[0].strip()
    parts = [p for p in head.split(".") if p]
    if not parts:
        return None
    name = parts[-1]
    return name if _IDENT.fullmatch(name) else None


def _module_names(path: str) -> set[str]:
    """Import names that could refer to a Python file: `pkg/auth.py` gives auth, pkg.auth."""
    stem = path[:-3] if path.endswith(".py") else path.rstrip("/")
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    parts = [p for p in stem.split("/") if p]
    return {".".join(parts[i:]) for i in range(len(parts))}


def python_uses_name(source: str, name: str) -> bool:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name:
            return True
        if isinstance(node, ast.Attribute) and node.attr == name:
            return True
        if isinstance(node, ast.ImportFrom) and any(a.name == name for a in node.names):
            return True
        if isinstance(node, ast.Import) and any(a.name.split(".")[-1] == name for a in node.names):
            return True
    return False


def python_imports_module(source: str, modules: set[str]) -> bool:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name in modules for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod and (mod in modules or any(mod.endswith("." + m) for m in modules)):
                return True
            if any(a.name in modules for a in node.names):  # from pkg import auth
                return True
    return False


def find_references(mirror: GitMirror, project_id: str, ref: str, target: str,
                    kind: str) -> tuple[list[str], str]:
    """Return (referencing files, method)."""
    files = mirror.list_files(project_id, ref)
    file_set = set(files)
    clean = target.strip().replace("\\", "/")
    if clean.startswith("./"):
        clean = clean[2:]

    if kind == "route":
        match = _ROUTE.search(clean)
        if match:
            route = match.group(1)
            hits = mirror.grep(project_id, ref, route, word=False, fixed=True, pathspecs=["."])
            return hits, "grep_fixed_route"

    is_dir = clean.endswith("/") and any(f.startswith(clean) for f in files)
    if clean in file_set or is_dir:
        return _path_references(mirror, project_id, ref, clean, files), "path"

    name = symbol_name(clean)
    if not name:
        hits = mirror.grep(project_id, ref, clean, word=False, fixed=True, pathspecs=["."])
        return hits, "grep_fixed"
    candidates = mirror.grep(project_id, ref, name, word=True, fixed=True, pathspecs=["*.py"])
    py_hits = []
    for path in candidates:
        source = mirror.read_blob(project_id, ref, path)
        if source is not None and python_uses_name(source, name):
            py_hits.append(path)
    others = mirror.grep(project_id, ref, name, word=True, fixed=True, pathspecs=[".", ":(exclude)*.py"])
    return sorted(set(py_hits) | set(others)), "ast+grep"


def _path_references(mirror: GitMirror, project_id: str, ref: str, target: str, files: list[str]) -> list[str]:
    hits: set[str] = set()
    targets = [f for f in files if f.startswith(target)] if target.endswith("/") else [target]
    py_targets = [t for t in targets if t.endswith(".py")]
    if py_targets:
        modules: set[str] = set()
        for t in py_targets:
            modules |= _module_names(t)
        stems = {m.split(".")[-1] for m in modules}
        candidates: set[str] = set()
        for stem in stems:
            candidates |= set(mirror.grep(project_id, ref, stem, word=True, fixed=True, pathspecs=["*.py"]))
        for path in sorted(candidates - set(targets)):
            source = mirror.read_blob(project_id, ref, path)
            if source is not None and python_imports_module(source, modules):
                hits.add(path)
    for t in targets:
        if t.endswith(".py"):
            continue
        base = posixpath.basename(t.rstrip("/"))
        if base:
            hits |= set(mirror.grep(project_id, ref, base, word=False, fixed=True, pathspecs=["."]))
    return sorted(hits - set(targets))


def compute(mirror: GitMirror, project_id: str, repo_url: str | None, branch: str | None,
            default_branch: str, target: str, kind: str) -> tuple[list[str], str | None, str, str | None]:
    """Return (files, ref, method, error). Uses the contract branch, else the default branch."""
    try:
        if not mirror.exists(project_id):
            return [], None, "none", "repository mirror unavailable (no repo_url or not fetched yet)"
        ref = None
        if branch and mirror.has_branch(project_id, branch):
            ref = f"refs/heads/{branch}"
        elif mirror.has_branch(project_id, default_branch):
            ref = f"refs/heads/{default_branch}"
        if ref is None:
            return [], None, "none", "neither the contract branch nor the default branch is in the mirror"
        files, method = find_references(mirror, project_id, ref, target, kind)
        return files, ref, method, None
    except (GitError, OSError) as exc:
        log.warning("blast radius failed: %s", exc)
        return [], None, "none", str(exc)[:300]
