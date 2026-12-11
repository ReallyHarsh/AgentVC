"""Ledger snapshot, decision log and rule-based situational briefs."""

from __future__ import annotations

import posixpath
from typing import Any

from server.services import event_service, lease_service, notice_service, project_service
from server.services.claim_service import normalize_paths
from server.services.common import Caller, Invalid, ServiceContext, new_id
from server.services.paths import overlaps
from server.storage.interfaces import Claim, Contract, Decision, UnitOfWork

LIVE_STATUSES = ("active", "stale", "pending_approval")


def _claim_dict(uow: UnitOfWork, claim: Claim, agents_cache: dict) -> dict[str, Any]:
    if claim.agent_id not in agents_cache:
        agents_cache[claim.agent_id] = uow.agents.get(claim.agent_id)
    agent = agents_cache[claim.agent_id]
    return {
        "id": claim.id,
        "agent_id": claim.agent_id,
        "human": agent.human_name if agent else None,
        "tool": agent.tool if agent else None,
        "label": agent.label if agent else None,
        "branch": claim.branch,
        "base_sha": claim.base_sha,
        "task": claim.task,
        "intent": claim.intent,
        "status": claim.status,
        "paths": [{"path": p.path, "mode": p.mode} for p in claim.paths],
        "lease_expires_at": claim.lease_expires_at,
        "created_at": claim.created_at,
        "forced_by": claim.forced_by,
        "approved_by": claim.approved_by,
        "context": claim.context,
    }


def contract_dict(contract: Contract) -> dict[str, Any]:
    return {**event_service.contract_snapshot(contract), "blast": contract.blast,
            "created_at": contract.created_at}


def get_ledger(ctx: ServiceContext, project_id: str, events_limit: int = 50,
               caller: Caller | None = None) -> dict[str, Any]:
    with ctx.storage.write() as uow:  # write: the lease sweep keeps the snapshot honest
        project = project_service.get_project(uow, project_id)
        lease_service.sweep(uow, project_id, ctx.now())
        cache: dict = {}
        claims = [_claim_dict(uow, c, cache) for c in uow.claims.list(project_id, statuses=LIVE_STATUSES)]
        contracts = [contract_dict(c) for c in uow.contracts.list(project_id, limit=20)]
        decisions = [{"id": d.id, "text": d.text, "agent_id": d.agent_id, "human_id": d.human_id,
                      "created_at": d.created_at} for d in uow.decisions.recent(project_id, 20)]
        events = [event_service.event_dict(e) for e in uow.events.recent(project_id, events_limit)]
        unread = notice_service.unread_summary(uow, caller.agent_id if caller else None)
        return {
            "project": project.id,
            "default_branch": project.default_branch,
            "require_claim": project_service.require_claim(project),
            "protected": project_service.protected_patterns(uow, project_id),
            "claims": claims,
            "contracts": contracts,
            "decisions": decisions,
            "recent_events": events,
            "unread_notices": unread,
            "priority_directives": notice_service.priority_directives(unread),
        }


def log_decision(ctx: ServiceContext, caller: Caller, project_id: str, text: str) -> dict[str, Any]:
    if not text.strip():
        raise Invalid("decision text is required")
    with ctx.storage.write() as uow:
        project_service.get_project(uow, project_id)
        now = ctx.now()
        decision = Decision(new_id("d"), project_id, caller.agent_id, caller.human_id, text.strip(), now)
        uow.decisions.add(decision)
        event_service.emit(uow, now, project_id, "decision.logged",
                           {"decision_id": decision.id, "text": decision.text, "human": caller.human_name},
                           agent_id=caller.agent_id)
        return {"id": decision.id, "text": decision.text, "created_at": now}


def _neighbors(a: str, b: str) -> bool:
    """Same parent directory, used to surface nearby work in briefs."""
    parent_a = posixpath.dirname(a.rstrip("/"))
    parent_b = posixpath.dirname(b.rstrip("/"))
    return parent_a == parent_b


def get_brief(ctx: ServiceContext, caller: Caller, project_id: str, task: str,
              raw_paths: list[str]) -> str:
    """Deterministic situational brief for an agent at task start."""
    paths = normalize_paths(raw_paths) if raw_paths else []
    with ctx.storage.write() as uow:
        project_service.get_project(uow, project_id)
        lease_service.sweep(uow, project_id, ctx.now())
        cache: dict = {}
        live = [c for c in uow.claims.list(project_id, statuses=("active", "pending_approval"))
                if c.agent_id != caller.agent_id]
        overlapping, nearby = [], []
        for c in live:
            hit = [p.path for p in c.paths for q in paths if overlaps(p.path, q)]
            near = [p.path for p in c.paths for q in paths if not overlaps(p.path, q) and _neighbors(p.path, q)]
            if hit:
                overlapping.append((c, hit))
            elif near:
                nearby.append((c, near))
        protected = project_service.protected_patterns(uow, project_id)
        protected_hits = sorted({q for q in paths for pat in protected if overlaps(q, pat)})
        contracts = uow.contracts.list(project_id, limit=10)
        unread = uow.notices.unread(caller.agent_id) if caller.agent_id else []
        decisions = uow.decisions.recent(project_id, 5)
        mine = (uow.claims.list(project_id, statuses=("active",), agent_id=caller.agent_id)
                if caller.agent_id else [])

        def who(c: Claim) -> str:
            d = _claim_dict(uow, c, cache)
            return f"{d['human']} ({d['tool']}) on {d['branch'] or 'no branch'}"

        def _fmt_ctx(ctx_data: dict[str, Any] | None) -> list[str]:
            if not ctx_data:
                return []
            out: list[str] = []
            if ctx_data.get("progress"):
                out.append(f"stage: {ctx_data['progress']}")
            if ctx_data.get("symbols"):
                out.append(f"symbols: {', '.join(ctx_data['symbols'])}")
            if ctx_data.get("working_summary"):
                out.append(f"working on: {ctx_data['working_summary']}")
            if ctx_data.get("assumptions"):
                out.append(f"assumptions: {ctx_data['assumptions']}")
            return out

        lines = [f"# AgentVCS brief: {project_id}"]
        if task:
            lines.append(f"Task: {task}")
        if paths:
            lines.append("Paths of interest: " + ", ".join(paths))
        lines.append("")
        lines.append("## Do not edit (held by others)" if overlapping else "## Overlapping claims: none")
        for c, hit in overlapping:
            modes = {p.path: p.mode for p in c.paths}
            lines.append(f"- {', '.join(sorted(set(hit)))} [{'/'.join(sorted({modes[h] for h in hit}))}] "
                         f"held by {who(c)}: {c.intent} (claim {c.id}, {c.status})")
            for detail in _fmt_ctx(c.context):
                lines.append(f"  - {detail}")
        if nearby:
            lines.append("## Nearby work (same directories)")
            for c, near in nearby:
                lines.append(f"- {', '.join(sorted(set(near)))} by {who(c)}: {c.intent}")
                for detail in _fmt_ctx(c.context):
                    lines.append(f"  - {detail}")
        recent_done = []
        for dc in uow.claims.list(project_id, statuses=("done",))[:15]:
            if not paths or any(overlaps(p.path, q) for p in dc.paths for q in paths):
                if dc.summary or dc.context:
                    recent_done.append(dc)
            if len(recent_done) >= 3:
                break
        if recent_done:
            lines.append("## Recently released context")
            for dc in recent_done:
                lines.append(f"- {', '.join(p.path for p in dc.paths)} by {who(dc)}: {dc.summary or dc.intent}")
                for detail in _fmt_ctx(dc.context):
                    lines.append(f"  - {detail}")
        if protected_hits:
            lines.append("## Protected paths (need human approval)")
            lines += [f"- {p}" for p in protected_hits]
        if mine:
            lines.append("## Your active claims")
            lines += [f"- {c.id}: {', '.join(p.path for p in c.paths)} ({c.intent})" for c in mine]
        relevant = [k for k in contracts if not paths or any(
            overlaps(q, k.target) or k.target in q or (k.blast and any(
                overlaps(q, f) for f in k.blast.get("files", []))) for q in paths)]
        if relevant:
            lines.append("## Recent interface contracts")
            for k in relevant:
                lines.append(f"- [{k.status}] {k.kind} {k.target}: {k.before_text or '?'} -> {k.after_text or '?'}")
        if unread:
            lines.append(f"## Unread notices ({len(unread)}): call inbox")
            lines += [f"- {n.kind}: {n.payload.get('summary', '')}" for n in unread[:10]]
        if decisions:
            lines.append("## Latest decisions")
            lines += [f"- {d.text}" for d in decisions]
        return "\n".join(lines)
