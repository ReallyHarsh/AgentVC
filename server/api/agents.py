"""Agent session routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from server.api.deps import current_human, get_ctx
from server.models.api import (
    AdminNoticeRequest, PasskeyCreateRequest, PasskeyCreateResponse,
    PasskeyPairRequest, PasskeyPairResponse, RevokeRequest, SessionRequest, SessionResponse,
)
from server.services import access_service, agent_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["agents"])


@router.post("/agents/session", response_model=SessionResponse)
def register_session(body: SessionRequest, caller: Caller = Depends(current_human),
                     ctx: ServiceContext = Depends(get_ctx)):
    return agent_service.register_session(ctx, caller, body.project, body.tool, body.label)


@router.post("/agents/passkey", response_model=PasskeyCreateResponse)
def create_passkey(body: PasskeyCreateRequest, caller: Caller = Depends(current_human),
                   ctx: ServiceContext = Depends(get_ctx)):
    """Create a short-lived, single-use passkey for pairing an agent."""
    return agent_service.create_passkey(
        ctx, caller, body.project, tool=body.tool, label=body.label, ttl_seconds=body.ttl_seconds,
    )


@router.post("/agents/pair", response_model=PasskeyPairResponse)
def pair_with_passkey(body: PasskeyPairRequest, ctx: ServiceContext = Depends(get_ctx)):
    """Redeem a single-use passkey to obtain a scoped, non-admin agent token and session."""
    return agent_service.pair_with_passkey(ctx, body.passkey, tool=body.tool, label=body.label)


@router.get("/agents")
def list_agents(project: str = Query(min_length=1, max_length=64), _: Caller = Depends(current_human),
                ctx: ServiceContext = Depends(get_ctx)):
    return agent_service.list_agents(ctx, project)


@router.post("/agents/{agent_id}/notice", tags=["admin"])
def send_agent_notice(agent_id: str, body: AdminNoticeRequest, caller: Caller = Depends(current_human),
                      ctx: ServiceContext = Depends(get_ctx)):
    """Admin: send a notice or priority directive directly to an agent's inbox."""
    return agent_service.send_notice(ctx, caller, agent_id, body.message, kind=body.kind, priority=body.priority)


@router.post("/agents/{agent_id}/pause", tags=["admin"])
def pause_agent(agent_id: str, body: RevokeRequest | None = None, caller: Caller = Depends(current_human),
                ctx: ServiceContext = Depends(get_ctx)):
    """Admin: freeze an agent's lease and block new claims/pushes until resumed."""
    return access_service.pause_agent(ctx, caller, agent_id, body.reason if body else None)


@router.post("/agents/{agent_id}/resume", tags=["admin"])
def resume_agent(agent_id: str, caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: resume a paused agent session."""
    return access_service.resume_agent(ctx, caller, agent_id)


@router.post("/agents/{agent_id}/revoke", tags=["admin"])
def revoke_agent(agent_id: str, body: RevokeRequest | None = None, caller: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    """Admin: revoke one agent session. Its X-Agent-Id is refused from now on and its live
    claims are abandoned."""
    return access_service.revoke_agent(ctx, caller, agent_id, body.reason if body else None)


@router.post("/agents/{agent_id}/restore", tags=["admin"])
def restore_agent(agent_id: str, caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: allow a revoked agent session to work again."""
    return access_service.restore_agent(ctx, caller, agent_id)
