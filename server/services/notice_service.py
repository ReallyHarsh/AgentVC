"""Notices: pull-based messages to agents, read through `inbox`."""

from __future__ import annotations

from typing import Any

from server.services import event_service
from server.services.common import Caller, Invalid, ServiceContext, new_id
from server.storage.interfaces import Notice, UnitOfWork

NOTICE_KINDS = {"contract_change", "claim_overlap", "claim_taken_over", "approval", "info", "warning", "directive"}


def is_high_priority(notice_or_item: Notice | dict[str, Any]) -> bool:
    if isinstance(notice_or_item, Notice):
        return notice_or_item.kind == "directive" or notice_or_item.payload.get("priority") == "high"
    payload = notice_or_item.get("payload") or {}
    return notice_or_item.get("kind") == "directive" or notice_or_item.get("priority") == "high" or payload.get("priority") == "high"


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
        "priority": "high" if is_high_priority(notice) else "normal",
        "payload": notice.payload,
        "created_at": notice.created_at,
        "read_at": notice.read_at,
    }


def unread_summary(uow: UnitOfWork, agent_id: str | None) -> list[dict[str, Any]]:
    """Compact list of unread notices without marking them read (high-priority directives first)."""
    if not agent_id:
        return []
    items = [
        {
            "id": n.id,
            "kind": n.kind,
            "priority": "high" if is_high_priority(n) else "normal",
            "summary": n.payload.get("summary", ""),
            "created_at": n.created_at,
            "payload": n.payload,
        }
        for n in uow.notices.unread(agent_id)
    ]
    items.sort(key=lambda item: (0 if item["priority"] == "high" else 1, item["created_at"]))
    return items


def priority_directives(unread: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only high-priority steering directives from an unread_notices list."""
    return [item for item in unread if is_high_priority(item)]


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
