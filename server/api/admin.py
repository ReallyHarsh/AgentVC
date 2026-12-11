"""Forecast, project listing, policy sync and manual analysis sync routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from server.analysis import forecast, honesty
from server.api.deps import current_human, get_ctx
from server.gitmirror import GitError
from server.models.api import PolicySyncRequest, RevokeRequest
from server.services import access_service, auth_service, project_service
from server.services.common import Caller, Forbidden, Invalid, ServiceContext

router = APIRouter(tags=["analysis"])


@router.get("/forecast")
def get_forecast(project: str = Query(min_length=1, max_length=64), _: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    return forecast.matrix(ctx, project)


@router.get("/projects", tags=["admin"])
def list_projects(_: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    with ctx.storage.read() as uow:
        return [{"id": p.id, "repo_url": p.repo_url, "default_branch": p.default_branch} for p in uow.projects.list()]


@router.get("/projects/{project_id}/policies", tags=["admin"])
def get_policies(project_id: str, _: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    with ctx.storage.read() as uow:
        project = project_service.get_project(uow, project_id)
        return {
            "project": project.id,
            "require_claim": project_service.require_claim(project),
            "protected": project_service.protected_patterns(uow, project_id),
            "max_exclusive_paths": project_service.max_exclusive_files(project),
            "disallow_top_level_dir_exclusive": project_service.disallow_top_level_dir_exclusive(project),
            "lease_seconds": project_service.lease_seconds(project),
        }


@router.put("/projects/{project_id}/policies", tags=["admin"])
def put_policies(project_id: str, body: PolicySyncRequest, caller: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    """Sync project policies (require_claim, protected, limits) from .avcs/config.yml."""
    if not caller.is_admin:
        raise Forbidden("updating project policies requires an admin")
    return project_service.update_policies(ctx, project_id, body.model_dump(exclude_none=True))


@router.post("/admin/sync", tags=["admin"])
def admin_sync(request: Request, project: str | None = Query(default=None, max_length=64),
               caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: immediately fetch project mirror(s) and recompute merge forecasts and honesty scores."""
    if not caller.is_admin:
        raise Forbidden("sync requires an admin")
    mirror = request.app.state.mirror
    with ctx.storage.read() as uow:
        projects = [project_service.get_project(uow, project)] if project else uow.projects.list()
    synced: list[dict] = []
    for p in projects:
        mirror_ok = False
        mirror_err = None
        try:
            mirror_ok = mirror.sync(p.id, p.repo_url, force=True)
        except (GitError, OSError) as exc:
            mirror_err = str(exc)[:300]
            mirror_ok = mirror.exists(p.id)
        pairs = forecast.update(ctx, mirror, p.id, throttle=None) if mirror_ok else []
        honesty_count = 0
        if mirror_ok:
            for branch in forecast.forecast_branches(ctx, p.id):
                honesty_count += len(honesty.score_branch(ctx, mirror, p.id, branch))
        synced.append({
            "project": p.id,
            "mirror_synced": mirror_ok,
            "error": mirror_err,
            "forecast_pairs": len(pairs),
            "honesty_claims": honesty_count,
        })
    return {"ok": True, "projects": synced}


@router.get("/admin/humans", tags=["admin"])
def list_humans(caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: every human with their access status and agent sessions."""
    return access_service.list_humans(ctx, caller)


@router.post("/admin/humans/{name}/revoke", tags=["admin"])
def revoke_human(name: str, body: RevokeRequest | None = None, caller: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    """Admin: revoke a human's token. Every request with it fails, across all their agent
    sessions, the CLI, MCP and the dashboard; their live claims are abandoned."""
    return access_service.revoke_human(ctx, caller, name, body.reason if body else None)


@router.post("/admin/humans/{name}/restore", tags=["admin"])
def restore_human(name: str, caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: re-enable a revoked human's existing token."""
    return access_service.restore_human(ctx, caller, name)
class CreateHumanRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    is_admin: bool = False


class CreateProjectRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    repo_url: str | None = Field(default=None, max_length=500)
    default_branch: str | None = Field(default="main", max_length=128)


@router.post("/admin/humans", tags=["admin"])
def create_human(body: CreateHumanRequest, caller: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    """Admin: create a new human and return their Bearer token once."""
    if not caller.is_admin:
        raise Forbidden("creating users requires an admin")
    human, token = auth_service.create_human(ctx, body.name.strip(), body.is_admin)
    return {"name": human.name, "is_admin": human.is_admin, "token": token}


@router.post("/admin/humans/{name}/rotate", tags=["admin"])
def rotate_human_token(name: str, caller: Caller = Depends(current_human),
                       ctx: ServiceContext = Depends(get_ctx)):
    """Admin: issue a fresh Bearer token for an existing human (shown once)."""
    if not caller.is_admin:
        raise Forbidden("rotating tokens requires an admin")
    token = auth_service.rotate_token(ctx, name)
    return {"name": name, "token": token}


class ResetSystemRequest(BaseModel):
    confirm: str = Field(min_length=1, max_length=16)


@router.post("/admin/reset", tags=["admin"])
def reset_system(body: ResetSystemRequest, request: Request, caller: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    """Admin: wipe all runtime ledger state (agents, claims, contracts, passkeys, events, context)
    while preserving human accounts, projects, and path policies."""
    if not caller.is_admin:
        raise Forbidden("resetting the system requires an admin")
    if body.confirm.strip() != "RESET":
        raise Invalid("type RESET in the confirm field to reset the system")
    reset_fn = getattr(ctx.storage, "reset_runtime_state", None)
    if reset_fn is None:
        raise Invalid("storage backend does not support runtime reset")
    deleted = reset_fn()
    context_cleared = 0
    store = getattr(request.app.state, "context_store", None)
    if store is not None and hasattr(store, "clear"):
        context_cleared = store.clear()
    total = sum(deleted.values()) + context_cleared
    return {
        "ok": True,
        "deleted": {**deleted, "context": context_cleared},
        "total_deleted": total,
        "preserved": ["humans", "projects", "path_policies"],
    }


@router.post("/admin/projects", tags=["admin"])
def create_project(body: CreateProjectRequest, caller: Caller = Depends(current_human),
                   ctx: ServiceContext = Depends(get_ctx)):
    """Admin: create or update a project from the dashboard."""
    if not caller.is_admin:
        raise Forbidden("creating projects requires an admin")
    project = project_service.upsert_project(
        ctx,
        body.id.strip(),
        (body.repo_url or "").strip() or None,
        (body.default_branch or "main").strip(),
        {},
    )
    return {"id": project.id, "repo_url": project.repo_url, "default_branch": project.default_branch}