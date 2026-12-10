"""Notices: pull-based messages to agents, read through `inbox`."""

from __future__ import annotations

from typing import Any

from server.services import event_service
from server.services.common import Caller, Invalid, ServiceContext, new_id
from server.storage.interfaces import Notice, UnitOfWork

NOTICE_KINDS = {"contract_change", "claim_overlap", "claim_taken_over", "approval", "info", "warning"}


def create(uow: UnitOfWork, ts: str, project_id: str, to_agent: str, kind: str, summary: str,
           payload: dict[str, Any]) -> Notice:
    if kind not in NOTICE_KINDS:
        raise ValueError(f"unknown notice kind: {kind}")
    notice = Notice(new_id("n"), project_id, to_agent, kind, {"summary": summary, **payload}, ts, None)
    uow.notices.add(notice)
    event_service.emit(uow, ts, project_id, "notice.created",
                       {"notice_id": notice.id, "to_agent": to_agent, "kind": kind, "summary": summary},
                       agent_id=to_agent)
    return notice


def notice_dict(notice: Notice) -> dict[str, Any]:
    return {
        "id": notice.id,
        "kind": notice.kind,
        "payload": notice.payload,
        "created_at": notice.created_at,
        "read_at": notice.read_at,
    }


def unread_summary(uow: UnitOfWork, agent_id: str | None) -> list[dict[str, Any]]:
    """Compact list of unread notices without marking them read (piggybacked on responses)."""
    if not agent_id:
        return []
    return [
        {
            "id": n.id,
            "kind": n.kind,
            "summary": n.payload.get("summary", ""),
            "created_at": n.created_at,
            "payload": n.payload,
        }
        for n in uow.notices.unread(agent_id)
    ]


def inbox(ctx: ServiceContext, caller: Caller, mark_read: bool = True) -> list[dict[str, Any]]:
    if not caller.agent_id or not caller.project_id:
        raise Invalid("inbox requires an agent session")
    with ctx.storage.write() as uow:
        now = ctx.now()
        notices = uow.notices.unread(caller.agent_id)
        if mark_read and notices:
            ids = [n.id for n in notices]
            uow.notices.mark_read(ids, now)
            event_service.emit(uow, now, caller.project_id, "notice.read", {"notice_ids": ids},
                               agent_id=caller.agent_id)
        return [notice_dict(n) for n in notices]
