"""Forecast route and project listing (used by the dashboard)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from server.analysis import forecast
from server.api.deps import current_human, get_ctx
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["analysis"])


@router.get("/forecast")
def get_forecast(project: str = Query(min_length=1, max_length=64), _: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    return forecast.matrix(ctx, project)


@router.get("/projects", tags=["admin"])
def list_projects(_: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    with ctx.storage.read() as uow:
        return [{"id": p.id, "repo_url": p.repo_url, "default_branch": p.default_branch} for p in uow.projects.list()]
