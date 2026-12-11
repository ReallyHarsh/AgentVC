"""`avcs verify`: check changed files against the ledger.

The client computes `git diff --name-only base..head`; the server never sees code.
"""

from __future__ import annotations

from typing import Any

from server.services import event_service, lease_service, notice_service, project_service
from server.services.common import Caller, Invalid, ServiceContext
from server.services.paths import InvalidPath, covers, normalize_path
from server.storage.interfaces import Agent


def _who(agent: Agent | None) -> dict[str, Any]:
    if agent is None:
        return {"agent": None, "human": None, "tool": None}
    return {"agent": agent.id, "human": agent.human_name, "tool": agent.tool, "label": agent.label}


def verify(ctx: ServiceContext, caller: Caller, project_id: str, branch: str | None,
           changed_files: list[str], ci: bool = False) -> dict[str, Any]:
    files: list[str] = []
    for raw in changed_files:
        try:
            f = normalize_path(raw)
        except InvalidPath as exc:
            raise Invalid(f"invalid changed file: {exc}") from exc
        if not f.endswith("/"):
            files.append(f)
    files = sorted(set(files))

    with ctx.storage.write() as uow:
        now = ctx.now()
        project = project_service.get_project(uow, project_id)
        lease_service.sweep(uow, project_id, now)
        strict = project_service.require_claim(project)
        patterns = project_service.protected_patterns(uow, project_id)
        live = uow.claims.list(project_id, statuses=("active", "stale", "pending_approval"))
        # Claimant is identified by (project, branch); prefer matching agent_id when known.
        own = [c for c in live if branch and c.branch == branch]
        if caller.agent_id:
            agent_own = [c for c in own if c.agent_id == caller.agent_id]
            if agent_own:
                own = agent_own
        own_agent_ids = {c.agent_id for c in own}
        others = [c for c in live if c.status == "active" and c.agent_id not in own_agent_ids]
        agents: dict[str, Agent | None] = {}

        def agent(agent_id: str) -> Agent | None:
            if agent_id not in agents:
                agents[agent_id] = uow.agents.get(agent_id)
            return agents[agent_id]

        violations: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        paused_agent = agent(caller.agent_id) if caller.agent_id else None
        if paused_agent is not None and not paused_agent.paused_at:
            paused_agent = None
        if paused_agent is None:
            for c in own:
                cand = agent(c.agent_id)
                if cand is not None and cand.paused_at:
                    paused_agent = cand
                    break
        if paused_agent is not None:
            who_paused = paused_agent.paused_by or "admin"
            why_paused = f": {paused_agent.paused_reason}" if paused_agent.paused_reason else ""
            violations.append({
                "file": "*",
                "kind": "agent_paused",
                "message": f"Agent session {paused_agent.id} is paused by {who_paused}{why_paused}; git push blocked.",
            })
        for f in files:
            active_cover = [
                c for c in own
                if c.status == "active" and any(p.mode != "inferred_shared" and covers(p.path, f) for p in c.paths)
            ]
            stale_cover = [
                c for c in own
                if c.status == "stale" and any(p.mode != "inferred_shared" and covers(p.path, f) for p in c.paths)
            ]
            if project_service.protected_matches(f, patterns) and not active_cover:
                violations.append({"file": f, "kind": "protected_unapproved",
                                   "message": f"{f} is protected and has no approved claim on this branch"})
                continue
            if active_cover:
                continue
            if stale_cover:
                warnings.append({"file": f, "kind": "stale_claim",
                                 "message": f"{f} is covered by your claim {stale_cover[0].id}, "
                                            "but its lease expired"})
                continue
            holders = [c for c in others if any(covers(p.path, f) and p.mode == "exclusive" for p in c.paths)]
            if holders:
                h = holders[0]
                who = _who(agent(h.agent_id))
                violations.append({
                    "file": f, "kind": "held_by_other", "claim_id": h.id, "held_by": who,
                    "intent": h.intent,
                    "message": f"{f} is exclusively claimed by {who['human']} ({who['tool']}): {h.intent}",
                })
                continue
            entry = {"file": f, "kind": "undeclared_edit",
                     "message": f"{f} was edited without a claim on branch {branch or '?'}"}
            (violations if strict else warnings).append(entry)

        ok = not violations
        event_service.emit(uow, now, project_id, "verify.passed" if ok else "verify.failed", {
            "branch": branch, "ci": ci, "changed_count": len(files),
            "violations": violations, "warnings": warnings,
        }, agent_id=caller.agent_id)
        claimants = [{"claim_id": c.id, "status": c.status, **_who(agent(c.agent_id))} for c in own]
        unread = notice_service.unread_summary(uow, caller.agent_id)
        return {"ok": ok, "branch": branch, "claimants": claimants, "violations": violations,
                "warnings": warnings, "checked": len(files), "unread_notices": unread,
                "priority_directives": notice_service.priority_directives(unread)}
