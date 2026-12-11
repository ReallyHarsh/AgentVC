"""Claim routes: thin wrappers over claim_service and lease_service."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from server.api.deps import current_agent, current_human, get_ctx, optional_agent
from server.models.api import (
    CheckRequest, CheckResult, ClaimRequest, ClaimResult, ContextUpdateRequest, OkResponse, ReleaseRequest,
)
from server.services import claim_service, lease_service
from server.services.claim_service import ClaimInput
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["claims"])


@router.post("/claims", response_model=ClaimResult, response_model_exclude_none=True)
def create_claim(body: ClaimRequest, caller: Caller = Depends(current_agent),
                 ctx: ServiceContext = Depends(get_ctx)):
    return claim_service.claim(ctx, caller, ClaimInput(**body.model_dump()))


@router.post("/claims/check", response_model=CheckResult)
def check_paths(body: CheckRequest, caller: Caller = Depends(current_agent),
                ctx: ServiceContext = Depends(get_ctx)):
    return claim_service.check(ctx, caller, body.paths)


@router.post("/claims/{claim_id}/heartbeat", response_model=OkResponse)
def heartbeat(claim_id: str, caller: Caller = Depends(optional_agent),
              ctx: ServiceContext = Depends(get_ctx)):
    return lease_service.heartbeat(ctx, caller, claim_id)


@router.post("/claims/{claim_id}/release", response_model=OkResponse)
def release(claim_id: str, body: ReleaseRequest | None = None, caller: Caller = Depends(optional_agent),
            ctx: ServiceContext = Depends(get_ctx)):
    return claim_service.release(
        ctx, caller, claim_id,
        body.summary if body else "",
        body.context.model_dump() if body and body.context else None,
    )


@router.post("/claims/{claim_id}/context", response_model=OkResponse)
def update_context(claim_id: str, body: ContextUpdateRequest, caller: Caller = Depends(current_agent),
                   ctx: ServiceContext = Depends(get_ctx)):
    return claim_service.update_context(ctx, caller, claim_id, body.model_dump())


@router.post("/claims/{claim_id}/force", response_model=OkResponse, tags=["admin"])
def force(claim_id: str, caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: grant a contested attempt. `claim_id` is the `attempt_id` from the contested result."""
    return claim_service.force(ctx, caller, claim_id)


@router.post("/claims/{claim_id}/approve", response_model=OkResponse, tags=["admin"])
def approve(claim_id: str, caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """Admin: approve a claim on protected paths."""
    return claim_service.approve(ctx, caller, claim_id)
