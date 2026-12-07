"""Projects, their config (`.avcs/config.yml` values) and protected-path policies."""

from __future__ import annotations

import re
from typing import Any

import pathspec

from server.services.common import Invalid, NotFound, ServiceContext
from server.services.paths import InvalidPath, is_dir_prefix, normalize_path, overlaps
from server.storage.interfaces import PathPolicy, Project, UnitOfWork

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_LEASE_SECONDS = 1800
MIN_LEASE_SECONDS = 30
MAX_LEASE_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_EXCLUSIVE_FILES = 25
_GLOB_CHARS = re.compile(r"[*?\[\]]")


def get_project(uow: UnitOfWork, project_id: str) -> Project:
    project = uow.projects.get(project_id)
    if project is None:
        raise NotFound(f"project {project_id!r} not found")
    return project


def lease_seconds(project: Project) -> int:
    return int(project.config.get("lease_seconds", DEFAULT_LEASE_SECONDS))


def require_claim(project: Project) -> bool:
    return bool(project.config.get("require_claim", False))


def max_exclusive_files(project: Project) -> int:
    val = project.config.get("max_exclusive_paths", project.config.get("max_exclusive_files", DEFAULT_MAX_EXCLUSIVE_FILES))
    return int(val)


def disallow_top_level_dir_exclusive(project: Project) -> bool:
    return bool(project.config.get("disallow_top_level_dir_exclusive", True))


def normalize_protected_pattern(raw: str) -> str:
    """Normalize a protected policy pattern; allows gitignore globs (`*.lock`, `db/**`)."""
    if not isinstance(raw, str):
        raise InvalidPath("pattern must be a string")
    pat = raw.strip().replace("\\", "/")
    if not pat:
        raise InvalidPath("empty pattern")
    if "\x00" in pat:
        raise InvalidPath("pattern contains a NUL byte")
    if pat.startswith("/") or re.match(r"^[A-Za-z]:", pat):
        raise InvalidPath(f"absolute patterns are not allowed: {raw!r}")
    is_dir = pat.endswith("/")
    segments = [s for s in pat.split("/") if s not in ("", ".")]
    if not segments:
        raise InvalidPath(f"pattern refers to repository root: {raw!r}")
    if any(s == ".." for s in segments):
        raise InvalidPath(f"'..' segments are not allowed: {raw!r}")
    normalized = "/".join(segments)
    return normalized + "/" if is_dir else normalized


def protected_patterns(uow: UnitOfWork, project_id: str) -> list[str]:
    return [p.pattern for p in uow.policies.list(project_id) if p.policy == "protected"]


def protected_matches(path: str, patterns: list[str]) -> list[str]:
    """Match a claimed file or dir prefix against protected paths or gitignore globs."""
    matched: list[str] = []
    probe = path.rstrip("/")
    for pat in patterns:
        if _GLOB_CHARS.search(pat):
            spec = pathspec.GitIgnoreSpec.from_lines([pat])
            if spec.match_file(probe) or (is_dir_prefix(path) and (
                spec.match_file(path + "x") or pat.startswith(path)
            )):
                matched.append(pat)
        elif overlaps(path, pat):
            matched.append(pat)
    return matched


def _clean_project_config(config: dict[str, Any]) -> tuple[dict[str, Any], list[str] | None]:
    cfg = dict(config)
    protected = cfg.pop("protected", None)
    cleaned: dict[str, Any] = {}
    if "lease_seconds" in cfg and cfg["lease_seconds"] is not None:
        lease = int(cfg["lease_seconds"])
        if not MIN_LEASE_SECONDS <= lease <= MAX_LEASE_SECONDS:
            raise Invalid(f"lease_seconds must be between {MIN_LEASE_SECONDS} and {MAX_LEASE_SECONDS}")
        cleaned["lease_seconds"] = lease
    if "require_claim" in cfg and cfg["require_claim"] is not None:
        cleaned["require_claim"] = bool(cfg["require_claim"])
    max_excl = cfg.get("max_exclusive_paths", cfg.get("max_exclusive_files"))
    if max_excl is not None:
        max_val = int(max_excl)
        if not 1 <= max_val <= 500:
            raise Invalid("max_exclusive_paths must be between 1 and 500")
        cleaned["max_exclusive_paths"] = max_val
        cleaned["max_exclusive_files"] = max_val
    if "disallow_top_level_dir_exclusive" in cfg and cfg["disallow_top_level_dir_exclusive"] is not None:
        cleaned["disallow_top_level_dir_exclusive"] = bool(cfg["disallow_top_level_dir_exclusive"])
    patterns: list[str] | None = None
    if protected is not None:
        try:
            patterns = sorted({normalize_protected_pattern(p) for p in protected})
        except InvalidPath as exc:
            raise Invalid(f"invalid protected path: {exc}") from exc
    return cleaned, patterns


def upsert_project(ctx: ServiceContext, project_id: str, repo_url: str | None = None,
                   default_branch: str | None = None, config: dict[str, Any] | None = None) -> Project:
    """Create or update a project from an admin command. `config` mirrors `.avcs/config.yml`."""
    if not PROJECT_ID_RE.match(project_id):
        raise Invalid("project id must be 1-64 chars of letters, digits, '.', '_' or '-'")
    cleaned, patterns = _clean_project_config(config or {})
    with ctx.storage.write() as uow:
        now = ctx.now()
        project = uow.projects.get(project_id)
        if project is None:
            project = Project(project_id, project_id, repo_url, default_branch or "main", cleaned, now)
            uow.projects.add(project)
        else:
            if repo_url is not None:
                project.repo_url = repo_url
            if default_branch is not None:
                project.default_branch = default_branch
            project.config.update(cleaned)
            uow.projects.update(project)
        if patterns is not None:
            uow.policies.replace(project_id, [PathPolicy(project_id, p, "protected") for p in patterns])
        return project


def update_policies(ctx: ServiceContext, project_id: str, config: dict[str, Any]) -> dict[str, Any]:
    """Update a project's policies (`require_claim`, `protected`, limits) via PUT /projects/{id}/policies."""
    cleaned, patterns = _clean_project_config(config)
    with ctx.storage.write() as uow:
        project = get_project(uow, project_id)
        if cleaned:
            project.config.update(cleaned)
            uow.projects.update(project)
        if patterns is not None:
            uow.policies.replace(project_id, [PathPolicy(project_id, p, "protected") for p in patterns])
        current_patterns = protected_patterns(uow, project_id)
        return {
            "ok": True,
            "project": project_id,
            "require_claim": require_claim(project),
            "protected": current_patterns,
            "max_exclusive_paths": max_exclusive_files(project),
            "disallow_top_level_dir_exclusive": disallow_top_level_dir_exclusive(project),
            "lease_seconds": lease_seconds(project),
        }
