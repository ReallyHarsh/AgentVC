"""Ledger, decisions, briefs and forecast routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from server.api.deps import current_agent, get_ctx, optional_agent, project_for
from server.models.api import BriefRequest, DecisionRequest
from server.services import ledger_service
from server.services.common import Caller, ServiceContext

router = APIRouter(tags=["ledger"])


@router.get("/ledger")
def get_ledger(project: str | None = Query(default=None, max_length=64),
               caller: Caller = Depends(optional_agent), ctx: ServiceContext = Depends(get_ctx)):
    return ledger_service.get_ledger(ctx, project_for(caller, project), caller=caller)


@router.post("/decisions")
def log_decision(body: DecisionRequest, project: str | None = Query(default=None, max_length=64),
                 caller: Caller = Depends(optional_agent), ctx: ServiceContext = Depends(get_ctx)):
    return ledger_service.log_decision(ctx, caller, project_for(caller, project), body.text)


@router.post("/brief", response_class=PlainTextResponse)
def get_brief(body: BriefRequest, caller: Caller = Depends(current_agent),
              ctx: ServiceContext = Depends(get_ctx)):
    """Rule-based situational brief (not in the brief's REST table; used by the MCP `get_brief`)."""
    return ledger_service.get_brief(ctx, caller, project_for(caller, None), body.task, body.paths)
