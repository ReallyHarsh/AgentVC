"""Agent sessions and the agent list (with claim-honesty scores)."""

from __future__ import annotations

import re
import secrets
from typing import Any

from server.services import access_service, auth_service, event_service, lease_service, notice_service, project_service
from server.services.common import (
    Caller, Forbidden, Invalid, NotFound, ServiceContext, Unauthorized, add_seconds, new_id,
)
from server.storage.interfaces import Agent, AgentToken, Passkey, UnitOfWork

# Tool names are free-form slugs: the server never hard-codes specific agent tools.
TOOL_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
LABEL_MAX = 64
# Re-announce an existing agent on the event log at most this often.
SESSION_EVENT_INTERVAL_SECONDS = 600
_PASSKEY_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
PASSKEY_TTL_DEFAULT = 600


def _generate_passkey() -> str:
    raw = "".join(secrets.choice(_PASSKEY_ALPHABET) for _ in range(12))
    return f"AVCS-{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"


def _normalize_passkey(value: str) -> str:
    cleaned = re.sub(r"[\s-]+", "", (value or "").strip().upper())
    if cleaned.startswith("AVCS"):
        cleaned = cleaned[4:]
    if len(cleaned) != 12 or any(ch not in _PASSKEY_ALPHABET for ch in cleaned):
        raise Unauthorized("invalid or expired passkey")
    return f"AVCS-{cleaned[0:4]}-{cleaned[4:8]}-{cleaned[8:12]}"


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


def create_passkey(ctx: ServiceContext, caller: Caller, project_id: str,
                   tool: str | None = "custom", label: str | None = None,
                   ttl_seconds: int = PASSKEY_TTL_DEFAULT) -> dict[str, Any]:
    """Mint a short-lived, single-use passkey that an agent can redeem via POST /agents/pair."""
    clean_tool: str | None = None
    if tool is not None and tool.strip():
        clean_tool = tool.strip().lower()
        if not TOOL_RE.match(clean_tool):
            raise Invalid("tool must be a lowercase slug such as 'antigravity'")
    clean_label = (label.strip()[:LABEL_MAX] or None) if label is not None else None
    code = _generate_passkey()
    code_hash = auth_service.hash_token(code)
    with ctx.storage.write() as uow:
        now = ctx.now()
        project = project_service.get_project(uow, project_id)
        expires_at = add_seconds(now, ttl_seconds)
        pk = Passkey(
            id=new_id("pk"),
            code_hash=code_hash,
            human_id=caller.human_id,
            project_id=project.id,
            tool=clean_tool,
            label=clean_label,
            expires_at=expires_at,
            created_at=now,
        )
        uow.passkeys.add(pk)
    return {
        "id": pk.id,
        "passkey": code,
        "project": project.id,
        "human": caller.human_name,
        "tool": clean_tool,
        "label": clean_label,
        "expires_at": expires_at,
    }


def pair_with_passkey(ctx: ServiceContext, passkey: str,
                      tool: str | None = None, label: str | None = None) -> dict[str, Any]:
    """Consume a single-use passkey and return a scoped, non-admin agent token + session."""
    normalized = _normalize_passkey(passkey)
    code_hash = auth_service.hash_token(normalized)
    raw_token = auth_service.new_agent_token()
    token_hash = auth_service.hash_token(raw_token)
    with ctx.storage.write() as uow:
        now = ctx.now()
        pk = uow.passkeys.get_by_code_hash(code_hash)
        if pk is None or pk.used_at is not None or pk.expires_at <= now:
            raise Unauthorized("invalid or expired passkey")
        owner = uow.humans.get(pk.human_id)
        if owner is None or owner.revoked_at:
            raise Unauthorized("passkey owner access has been revoked")
        project = project_service.get_project(uow, pk.project_id)

        resolved_tool = (tool or pk.tool or "custom").strip().lower()
        if not TOOL_RE.match(resolved_tool):
            raise Invalid("tool must be a lowercase slug such as 'antigravity'")
        resolved_label = label if (label is not None and label.strip()) else pk.label
        if resolved_label is not None:
            resolved_label = resolved_label.strip()[:LABEL_MAX] or None

        existing_count = len(uow.agents.list(project.id))
        agent = uow.agents.upsert(Agent(new_id("a"), project.id, owner.id, resolved_tool, resolved_label, None))
        if agent.revoked_at:
            raise Forbidden(f"agent session {agent.id} has been revoked by an admin")
        if not uow.passkeys.consume(pk.id, now, agent.id):
            raise Unauthorized("passkey has already been used")

        uow.agent_tokens.add(AgentToken(
            token_hash=token_hash,
            agent_id=agent.id,
            human_id=owner.id,
            project_id=project.id,
            created_at=now,
        ))
        is_new = len(uow.agents.list(project.id)) != existing_count
        previous_seen = agent.last_seen
        uow.agents.touch(agent.id, now)
        if is_new or previous_seen is None or previous_seen < add_seconds(now, -SESSION_EVENT_INTERVAL_SECONDS):
            event_service.emit(uow, now, project.id, "agent.session",
                               {"agent_id": agent.id, "human": owner.name, "tool": resolved_tool,
                                "label": resolved_label}, agent_id=agent.id)
        lease_service.touch_agent(uow, agent.id, project.id, now)
        return {
            "token": raw_token,
            "agent_id": agent.id,
            "project": project.id,
            "human": owner.name,
            "tool": resolved_tool,
            "label": resolved_label,
            "passkey_id": pk.id,
        }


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
