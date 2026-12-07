"""Server-side verify, used by the CLI hooks and the GitHub Action."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from server.api.deps import get_ctx, optional_agent
from server.models.api import VerifyRequest, VerifyResult
from server.services import verify_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["enforcement"])


@router.post("/verify", response_model=VerifyResult)
def verify(body: VerifyRequest, caller: Caller = Depends(optional_agent),
           ctx: ServiceContext = Depends(get_ctx)):
    return verify_service.verify(ctx, caller, body.project, body.branch, body.changed_files, ci=body.ci)
