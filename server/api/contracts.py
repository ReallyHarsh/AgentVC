"""Interface contract routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from server.api.deps import current_agent, current_human, get_ctx
from server.models.api import ContractRequest
from server.services import contract_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["contracts"])


@router.post("/contracts")
def declare(body: ContractRequest, caller: Caller = Depends(current_agent),
            ctx: ServiceContext = Depends(get_ctx)):
    assert body.target is not None
    return contract_service.declare(ctx, caller, body.target, body.kind, body.before, body.after,
                                    claim_id=body.claim_id, branch=body.branch, new_symbol=body.new_symbol)


@router.get("/contracts/{contract_id}")
def get_contract(contract_id: str, _: Caller = Depends(current_human),
                 ctx: ServiceContext = Depends(get_ctx)):
    return contract_service.get(ctx, contract_id)
