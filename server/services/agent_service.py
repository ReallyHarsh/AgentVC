"""Agent sessions and the agent list (with claim-honesty scores)."""

from __future__ import annotations

import re
from typing import Any

from server.services import access_service, event_service, lease_service, notice_service, project_service
from server.services.common import (
    Caller, Forbidden, Invalid, NotFound, ServiceContext, add_seconds, new_id,
)
from server.storage.interfaces import Agent, UnitOfWork

# Tool names are free-form slugs: the server never hard-codes specific agent tools.
TOOL_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
LABEL_MAX = 64
# Re-announce an existing agent on the event log at most this often.
SESSION_EVENT_INTERVAL_SECONDS = 600


def register_session(ctx: ServiceContext, caller: Caller, project_id: str, tool: str,
                     label: str | None) -> dict[str, Any]:
    tool = (tool or "").strip().lower()
    if not TOOL_RE.match(tool):
        raise Invalid("tool must be a lowercase slug such as 'custom'")
    if label is not None:
        label = label.strip()[:LABEL_MAX] or None
    with ctx.storage.write() as uow:
        now = ctx.now()
        project = project_service.get_project(uow, project_id)
        existing_count = len(uow.agents.list(project.id))
        agent = uow.agents.upsert(Agent(new_id("a"), project.id, caller.human_id, tool, label, None))
        if agent.revoked_at:
            raise Forbidden(f"agent session {agent.id} ({tool}{' ' + label if label else ''}) "
                            "has been revoked by an admin")
        is_new = len(uow.agents.list(project.id)) != existing_count
        previous_seen = agent.last_seen
        uow.agents.touch(agent.id, now)
        if is_new or previous_seen is None or previous_seen < add_seconds(now, -SESSION_EVENT_INTERVAL_SECONDS):
            event_service.emit(uow, now, project.id, "agent.session",
                               {"agent_id": agent.id, "human": caller.human_name, "tool": tool,
                                "label": label}, agent_id=agent.id)
        lease_service.touch_agent(uow, agent.id, project.id, now)
        return {"agent_id": agent.id, "project": project.id, "human": caller.human_name,
                "tool": tool, "label": label}


def resolve_agent(ctx: ServiceContext, caller: Caller, agent_id: str) -> Caller:
    """Bind a request to an agent session owned by the caller; renews that agent's leases."""
    with ctx.storage.write() as uow:
        agent = uow.agents.get(agent_id)
        if agent is None:
            raise NotFound(f"agent {agent_id} not found; register a session first")
        if agent.human_id != caller.human_id:
            raise Forbidden("agent session belongs to another human")
        if agent.revoked_at:
            raise Forbidden(f"agent session {agent.id} has been revoked by an admin")
        if not agent.paused_at:
            lease_service.touch_agent(uow, agent.id, agent.project_id, ctx.now())
    return Caller(human_id=caller.human_id, human_name=caller.human_name, is_admin=caller.is_admin,
                  agent_id=agent.id, project_id=agent.project_id, tool=agent.tool, label=agent.label,
                  paused=bool(agent.paused_at))


def agent_score(uow: UnitOfWork, agent_id: str) -> float | None:
    records = uow.honesty.for_agent(agent_id, limit=10)
    if not records:
        return None
    return round(sum(r.precision for r in records) / len(records), 4)


def list_agents(ctx: ServiceContext, project_id: str) -> list[dict[str, Any]]:
    with ctx.storage.read() as uow:
        project_service.get_project(uow, project_id)
        active = uow.claims.list(project_id, statuses=("active",))
        out = []
        for agent in uow.agents.list(project_id):
            records = uow.honesty.for_agent(agent.id, limit=10)
            out.append({
                "agent_id": agent.id,
                "human": agent.human_name,
                "tool": agent.tool,
                "label": agent.label,
                "last_seen": agent.last_seen,
                "active_claims": sum(1 for c in active if c.agent_id == agent.id),
                "honesty_score": agent_score(uow, agent.id),
                "undeclared_recent": sorted({f for r in records for f in r.undeclared}),
                **access_service.agent_status(agent),
            })
        return out


def send_notice(ctx: ServiceContext, caller: Caller, agent_id: str, message: str,
                kind: str = "info", priority: str | None = None) -> dict[str, Any]:
    """Admin: send a direct notice or high-priority steering directive to an agent's inbox."""
    if not caller.is_admin:
        raise Forbidden("sending agent notices requires an admin")
    clean = message.strip()
    if not clean:
        raise Invalid("message is required")
    prio = "high" if (kind == "directive" or priority == "high") else "normal"
    prefix = f"[PRIORITY DIRECTIVE from admin {caller.human_name}]" if prio == "high" else f"[admin {caller.human_name}]"
    with ctx.storage.write() as uow:
        agent = uow.agents.get(agent_id)
        if agent is None:
            raise NotFound(f"agent {agent_id} not found")
        notice = notice_service.create(
            uow, ctx.now(), agent.project_id, agent.id, kind,
            f"{prefix} {clean}",
            {"from_admin": caller.human_name, "message": clean, "priority": prio},
        )
        return notice_service.notice_dict(notice)
