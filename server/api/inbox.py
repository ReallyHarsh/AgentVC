"""Inbox route: notices for the calling agent."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from server.api.deps import current_agent, get_ctx
from server.services import notice_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["inbox"])


@router.get("/inbox")
def inbox(mark_read: bool = Query(default=True), caller: Caller = Depends(current_agent),
          ctx: ServiceContext = Depends(get_ctx)):
    return notice_service.inbox(ctx, caller, mark_read=mark_read)
