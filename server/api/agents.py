"""Agent session routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from server.api.deps import current_human, get_ctx
from server.models.api import SessionRequest, SessionResponse
from server.services import agent_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["agents"])


@router.post("/agents/session", response_model=SessionResponse)
def register_session(body: SessionRequest, caller: Caller = Depends(current_human),
                     ctx: ServiceContext = Depends(get_ctx)):
    return agent_service.register_session(ctx, caller, body.project, body.tool, body.label)


@router.get("/agents")
def list_agents(project: str = Query(min_length=1, max_length=64), _: Caller = Depends(current_human),
                ctx: ServiceContext = Depends(get_ctx)):
    return agent_service.list_agents(ctx, project)
