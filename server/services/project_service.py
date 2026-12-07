"""Projects, their config (`.avcs/config.yml` values) and protected-path policies."""

from __future__ import annotations

import re
from typing import Any

from server.services.common import Invalid, NotFound, ServiceContext
from server.services.paths import InvalidPath, normalize_path, overlaps
from server.storage.interfaces import PathPolicy, Project, UnitOfWork

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_LEASE_SECONDS = 1800
MIN_LEASE_SECONDS = 30
MAX_LEASE_SECONDS = 7 * 24 * 3600


def get_project(uow: UnitOfWork, project_id: str) -> Project:
    project = uow.projects.get(project_id)
    if project is None:
        raise NotFound(f"project {project_id!r} not found")
    return project


def lease_seconds(project: Project) -> int:
    return int(project.config.get("lease_seconds", DEFAULT_LEASE_SECONDS))


def require_claim(project: Project) -> bool:
    return bool(project.config.get("require_claim", False))


def protected_patterns(uow: UnitOfWork, project_id: str) -> list[str]:
    return [p.pattern for p in uow.policies.list(project_id) if p.policy == "protected"]


def protected_matches(path: str, patterns: list[str]) -> list[str]:
    """Protected patterns are files or directory prefixes and use overlap semantics."""
    return [pat for pat in patterns if overlaps(path, pat)]


def upsert_project(ctx: ServiceContext, project_id: str, repo_url: str | None = None,
                   default_branch: str | None = None, config: dict[str, Any] | None = None) -> Project:
    """Create or update a project from an admin command. `config` mirrors `.avcs/config.yml`."""
    if not PROJECT_ID_RE.match(project_id):
        raise Invalid("project id must be 1-64 chars of letters, digits, '.', '_' or '-'")
    config = dict(config or {})
    protected = config.pop("protected", None)
    cleaned: dict[str, Any] = {}
    if "lease_seconds" in config:
        lease = int(config["lease_seconds"])
        if not MIN_LEASE_SECONDS <= lease <= MAX_LEASE_SECONDS:
            raise Invalid(f"lease_seconds must be between {MIN_LEASE_SECONDS} and {MAX_LEASE_SECONDS}")
        cleaned["lease_seconds"] = lease
    if "require_claim" in config:
        cleaned["require_claim"] = bool(config["require_claim"])
    patterns: list[str] | None = None
    if protected is not None:
        try:
            patterns = sorted({normalize_path(p) for p in protected})
        except InvalidPath as exc:
            raise Invalid(f"invalid protected path: {exc}") from exc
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
