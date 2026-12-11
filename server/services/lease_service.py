"""Leases: claims expire unless renewed; any agent call is a heartbeat."""

from __future__ import annotations

from server.services import event_service, notice_service
from server.services.common import Caller, Forbidden, NotFound, ServiceContext, add_seconds
from server.storage.interfaces import Claim, UnitOfWork

# Implicit renewals only emit `claim.renewed` when they move the lease by at least this much,
# so a chatty agent does not flood the event log.
RENEW_EVENT_MIN_SECONDS = 60


def sweep(uow: UnitOfWork, project_id: str, now: str) -> list[str]:
    """Mark active claims past their lease as stale. Returns the affected claim ids."""
    expired = uow.claims.expired_active(project_id, now)
    for claim in expired:
        claim.status = "stale"
        uow.claims.update(claim)
        event_service.emit(uow, now, project_id, "claim.stale", {"claim_id": claim.id},
                           agent_id=claim.agent_id, claim_id=claim.id)
    return [c.id for c in expired]


def _renew(uow: UnitOfWork, claim: Claim, now: str, force_event: bool) -> None:
    new_expiry = add_seconds(now, claim.lease_seconds)
    if new_expiry <= claim.lease_expires_at:
        return
    emit_event = force_event or claim.lease_expires_at < add_seconds(new_expiry, -RENEW_EVENT_MIN_SECONDS)
    claim.lease_expires_at = new_expiry
    uow.claims.update(claim)
    if emit_event:
        event_service.emit(uow, now, claim.project_id, "claim.renewed",
                           {"claim_id": claim.id, "lease_expires_at": new_expiry},
                           agent_id=claim.agent_id, claim_id=claim.id)


def touch_agent(uow: UnitOfWork, agent_id: str, project_id: str, now: str) -> None:
    """Heartbeat side effect of any authenticated agent call."""
    sweep(uow, project_id, now)
    uow.agents.touch(agent_id, now)
    for claim in uow.claims.list(project_id, statuses=("active",), agent_id=agent_id):
        _renew(uow, claim, now, force_event=False)


def heartbeat(ctx: ServiceContext, caller: Caller, claim_id: str) -> dict:
    with ctx.storage.write() as uow:
        now = ctx.now()
        claim = uow.claims.get(claim_id)
        if claim is None:
            raise NotFound(f"claim {claim_id} not found")
        agent = uow.agents.get(claim.agent_id)
        if agent is None or (agent.human_id != caller.human_id and not caller.is_admin):
            raise Forbidden("only the claim owner can renew its lease")
        sweep(uow, claim.project_id, now)
        claim = uow.claims.get(claim_id)
        assert claim is not None
        unread = notice_service.unread_summary(uow, caller.agent_id)
        directives = notice_service.priority_directives(unread)
        if agent.paused_at:
            return {"ok": False, "status": "paused", "paused": True,
                    "lease_expires_at": claim.lease_expires_at,
                    "unread_notices": unread, "priority_directives": directives}
        if claim.status != "active":
            return {"ok": False, "status": claim.status, "lease_expires_at": claim.lease_expires_at,
                    "unread_notices": unread, "priority_directives": directives}
        _renew(uow, claim, now, force_event=True)
        return {"ok": True, "status": claim.status, "lease_expires_at": claim.lease_expires_at,
                "unread_notices": unread, "priority_directives": directives}
