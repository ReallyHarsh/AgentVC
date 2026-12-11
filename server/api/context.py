"""Fast shared context endpoints backed by Redis + live SSE event emission."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from server.api.deps import get_ctx, optional_agent, project_for
from server.services import event_service, project_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["context"])


class ContextWrite(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    value: Any
    project: str | None = Field(default=None, min_length=1, max_length=64)
    ttl_seconds: int | None = Field(default=None, ge=1, le=604800)


@router.post("/context")
def publish_context(
    body: ContextWrite,
    request: Request,
    caller: Caller = Depends(optional_agent),
    ctx: ServiceContext = Depends(get_ctx),
):
    project_id = project_for(caller, body.project)
    ts = ctx.now()
    with ctx.storage.read() as uow:
        project_service.get_project(uow, project_id)

    entry = request.app.state.context_store.set(
        project_id,
        body.key,
        body.value,
        updated_by=caller.human_name,
        agent_id=caller.agent_id,
        updated_at=ts,
        ttl_seconds=body.ttl_seconds,
    )

    with ctx.storage.write() as uow:
        seq = event_service.emit(
            uow,
            ts,
            project_id,
            "context.updated",
            {"key": body.key, "updated_by": caller.human_name, "value": body.value},
            agent_id=caller.agent_id,
        )

    return {"ok": True, "seq": seq, **entry}


@router.get("/context/{key:path}")
def get_context(
    key: str,
    request: Request,
    project: str | None = Query(default=None, min_length=1, max_length=64),
    caller: Caller = Depends(optional_agent),
    ctx: ServiceContext = Depends(get_ctx),
):
    project_id = project_for(caller, project)
    with ctx.storage.read() as uow:
        project_service.get_project(uow, project_id)

    entry = request.app.state.context_store.get(project_id, key)
    if entry is None:
        return {"found": False, "project_id": project_id, "key": key, "value": None}
    return {"found": True, **entry}