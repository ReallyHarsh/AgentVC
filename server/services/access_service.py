"""Access revocation (admin only).

Two levels:
- An agent session (`agents` row): its X-Agent-Id is refused by every agent-scoped call and
  the same (human, tool, label) session cannot be registered again until restored.
- A human: every token-authenticated request fails, which covers all of that human's agent
  sessions, the CLI, MCP and the dashboard (cookie sessions re-check the token on each request).

Revoking abandons the revoked agents' live claims so teammates are not blocked until the
leases expire, and records `agent.revoked` / `human.revoked` on each affected project's ledger.
"""

from __future__ import annotations

from typing import Any

from server.services import event_service, notice_service
from server.services.common import Caller, Forbidden, Invalid, NotFound, ServiceContext
from server.storage.interfaces import Agent, Human, UnitOfWork

REASON_MAX = 500
LIVE_STATUSES = ("active", "stale", "pending_approval")


def _require_admin(caller: Caller) -> None:
    if not caller.is_admin:
        raise Forbidden("revoking or restoring access requires an admin")


def _reason(reason: str | None) -> str | None:
    clean = (reason or "").strip()[:REASON_MAX]
    return clean or None


def _abandon_claims(uow: UnitOfWork, now: str, agent: Agent, why: str, by: str) -> list[str]:
    released: list[str] = []
    for claim in uow.claims.list(agent.project_id, statuses=LIVE_STATUSES, agent_id=agent.id):
        claim.status = "abandoned"
        claim.released_at = now
        claim.summary = claim.summary or why
        uow.claims.update(claim)
        event_service.emit(uow, now, agent.project_id, "claim.abandoned",
                           {"claim_id": claim.id, "reason": why, "by": by},
                           agent_id=agent.id, claim_id=claim.id)
        released.append(claim.id)
    return released


def agent_status(agent: Agent) -> dict[str, Any]:
    return {
        "revoked": bool(agent.revoked_at or agent.human_revoked_at),
        "revoked_at": agent.revoked_at,
        "revoked_by": agent.revoked_by,
        "revoked_reason": agent.revoked_reason,
        "human_revoked": bool(agent.human_revoked_at),
        "paused": bool(agent.paused_at),
        "paused_at": agent.paused_at,
        "paused_by": agent.paused_by,
        "paused_reason": agent.paused_reason,
    }


def human_dict(uow: UnitOfWork, human: Human) -> dict[str, Any]:
    agents = uow.agents.list_for_human(human.id)
    return {
        "id": human.id,
        "name": human.name,
        "is_admin": human.is_admin,
        "created_at": human.created_at,
        "revoked": human.revoked_at is not None,
        "revoked_at": human.revoked_at,
        "revoked_by": human.revoked_by,
        "revoked_reason": human.revoked_reason,
        "agents": [{"agent_id": a.id, "project": a.project_id, "tool": a.tool, "label": a.label,
                    "last_seen": a.last_seen, "revoked": a.revoked_at is not None} for a in agents],
    }


# ---- agent sessions ----------------------------------------------------------------------

def revoke_agent(ctx: ServiceContext, caller: Caller, agent_id: str, reason: str | None = None) -> dict[str, Any]:
    _require_admin(caller)
    reason = _reason(reason)
    with ctx.storage.write() as uow:
        agent = uow.agents.get(agent_id)
        if agent is None:
            raise NotFound(f"agent {agent_id} not found")
        if agent.revoked_at:
            raise Invalid(f"agent {agent_id} is already revoked")
        now = ctx.now()
        uow.agents.set_revoked(agent.id, now, caller.human_name, reason)
        uow.agent_tokens.revoke_for_agent(agent.id, now)
        released = _abandon_claims(uow, now, agent, f"agent access revoked by admin {caller.human_name}",
                                   caller.human_id)
        event_service.emit(uow, now, agent.project_id, "agent.revoked", {
            "agent_id": agent.id, "human": agent.human_name, "tool": agent.tool, "label": agent.label,
            "by": caller.human_name, "reason": reason, "released_claims": released,
        }, agent_id=agent.id)
        agent = uow.agents.get(agent.id)
        return {"ok": True, "agent_id": agent_id, "released_claims": released, **agent_status(agent)}


def restore_agent(ctx: ServiceContext, caller: Caller, agent_id: str) -> dict[str, Any]:
    _require_admin(caller)
    with ctx.storage.write() as uow:
        agent = uow.agents.get(agent_id)
        if agent is None:
            raise NotFound(f"agent {agent_id} not found")
        if not agent.revoked_at:
            raise Invalid(f"agent {agent_id} is not revoked")
        now = ctx.now()
        uow.agents.set_revoked(agent.id, None, None, None)
        event_service.emit(uow, now, agent.project_id, "agent.restored", {
            "agent_id": agent.id, "human": agent.human_name, "tool": agent.tool, "label": agent.label,
            "by": caller.human_name,
        }, agent_id=agent.id)
        agent = uow.agents.get(agent.id)
        return {"ok": True, "agent_id": agent_id, **agent_status(agent)}


def pause_agent(ctx: ServiceContext, caller: Caller, agent_id: str, reason: str | None = None) -> dict[str, Any]:
    """Admin: freeze an agent's lease and block new claims/pushes until resumed."""
    _require_admin(caller)
    reason = _reason(reason)
    with ctx.storage.write() as uow:
        agent = uow.agents.get(agent_id)
        if agent is None:
            raise NotFound(f"agent {agent_id} not found")
        if agent.revoked_at or agent.human_revoked_at:
            raise Invalid(f"agent {agent_id} is revoked")
        if agent.paused_at:
            raise Invalid(f"agent {agent_id} is already paused")
        now = ctx.now()
        uow.agents.set_paused(agent.id, now, caller.human_name, reason)
        why = f": {reason}" if reason else ""
        notice_service.create(
            uow, now, agent.project_id, agent.id, "directive",
            f"[PRIORITY DIRECTIVE from admin {caller.human_name}] Session paused{why}. Stop editing and check with admin.",
            {"from_admin": caller.human_name, "message": f"Session paused{why}.", "priority": "high", "paused": True},
        )
        event_service.emit(uow, now, agent.project_id, "agent.paused", {
            "agent_id": agent.id, "human": agent.human_name, "tool": agent.tool, "label": agent.label,
            "by": caller.human_name, "reason": reason,
        }, agent_id=agent.id)
        agent = uow.agents.get(agent.id)
        return {"ok": True, "agent_id": agent_id, **agent_status(agent)}


def resume_agent(ctx: ServiceContext, caller: Caller, agent_id: str) -> dict[str, Any]:
    """Admin: unfreeze a paused agent session."""
    _require_admin(caller)
    with ctx.storage.write() as uow:
        agent = uow.agents.get(agent_id)
        if agent is None:
            raise NotFound(f"agent {agent_id} not found")
        if not agent.paused_at:
            raise Invalid(f"agent {agent_id} is not paused")
        now = ctx.now()
        uow.agents.set_paused(agent.id, None, None, None)
        notice_service.create(
            uow, now, agent.project_id, agent.id, "info",
            f"[admin {caller.human_name}] Session resumed; you may continue.",
            {"from_admin": caller.human_name, "message": "Session resumed; you may continue.", "priority": "normal"},
        )
        event_service.emit(uow, now, agent.project_id, "agent.resumed", {
            "agent_id": agent.id, "human": agent.human_name, "tool": agent.tool, "label": agent.label,
            "by": caller.human_name,
        }, agent_id=agent.id)
        agent = uow.agents.get(agent.id)
        return {"ok": True, "agent_id": agent_id, **agent_status(agent)}


# ---- humans --------------------------------------------------------------------------------

def list_humans(ctx: ServiceContext, caller: Caller) -> list[dict[str, Any]]:
    _require_admin(caller)
    with ctx.storage.read() as uow:
        return [human_dict(uow, h) for h in uow.humans.list()]


def _revoke_human(ctx: ServiceContext, name: str, by_name: str, by_id: str | None,
                  reason: str | None) -> dict[str, Any]:
    reason = _reason(reason)
    with ctx.storage.write() as uow:
        human = uow.humans.get_by_name(name)
        if human is None:
            raise NotFound(f"human {name!r} not found")
        if human.revoked_at:
            raise Invalid(f"{name} is already revoked")
        if human.is_admin:
            active_admins = [h for h in uow.humans.list() if h.is_admin and not h.revoked_at]
            if len(active_admins) <= 1:
                raise Invalid("cannot revoke the last active admin")
        now = ctx.now()
        uow.humans.set_revoked(human.id, now, by_name, reason)
        why = f"access for {human.name} revoked by {by_name}"
        released: list[str] = []
        by_project: dict[str, tuple[list[str], list[str]]] = {}
        for agent in uow.agents.list_for_human(human.id):
            agent_ids, claim_ids = by_project.setdefault(agent.project_id, ([], []))
            agent_ids.append(agent.id)
            freed = _abandon_claims(uow, now, agent, why, by_id or by_name)
            claim_ids.extend(freed)
            released.extend(freed)
        for project_id, (agent_ids, claim_ids) in by_project.items():
            event_service.emit(uow, now, project_id, "human.revoked", {
                "human": human.name, "by": by_name, "reason": reason,
                "agents": agent_ids, "released_claims": claim_ids,
            })
        return {"ok": True, **human_dict(uow, uow.humans.get(human.id)), "released_claims": released}


def _restore_human(ctx: ServiceContext, name: str, by_name: str) -> dict[str, Any]:
    with ctx.storage.write() as uow:
        human = uow.humans.get_by_name(name)
        if human is None:
            raise NotFound(f"human {name!r} not found")
        if not human.revoked_at:
            raise Invalid(f"{name} is not revoked")
        now = ctx.now()
        uow.humans.set_revoked(human.id, None, None, None)
        projects = sorted({a.project_id for a in uow.agents.list_for_human(human.id)})
        for project_id in projects:
            event_service.emit(uow, now, project_id, "human.restored", {"human": human.name, "by": by_name})
        return {"ok": True, **human_dict(uow, uow.humans.get(human.id))}


def revoke_human(ctx: ServiceContext, caller: Caller, name: str, reason: str | None = None) -> dict[str, Any]:
    _require_admin(caller)
    if name == caller.human_name:
        raise Invalid("you cannot revoke your own access")
    return _revoke_human(ctx, name, caller.human_name, caller.human_id, reason)


def restore_human(ctx: ServiceContext, caller: Caller, name: str) -> dict[str, Any]:
    _require_admin(caller)
    return _restore_human(ctx, name, caller.human_name)


def operator_revoke_human(ctx: ServiceContext, name: str, reason: str | None = None) -> dict[str, Any]:
    """`avcs-admin revoke-human`: run on the server machine, so no admin token is needed."""
    return _revoke_human(ctx, name, "server operator", None, reason)


def operator_restore_human(ctx: ServiceContext, name: str) -> dict[str, Any]:
    return _restore_human(ctx, name, "server operator")
