"""The claim engine (README section 6). Check-and-claim runs in one serialized transaction."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from server.services import event_service, lease_service, notice_service, project_service
from server.services.common import (
    Caller, Conflict, Forbidden, Invalid, NotFound, ServiceContext, add_seconds, new_id,
)
from server.services.paths import InvalidPath, normalize_path, overlaps
from server.storage.interfaces import Agent, Claim, ClaimPath, UnitOfWork

MODES = ("exclusive", "shared")
MAX_PATHS_PER_CLAIM = 500


@dataclass
class ClaimInput:
    paths: list[str]
    intent: str
    task: str = ""
    mode: str = "exclusive"
    branch: str | None = None
    base_sha: str | None = None
    lease_seconds: int | None = None


@dataclass
class _Analysis:
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)
    takeovers: dict[str, Claim] = field(default_factory=dict)
    # claim id -> (other claim, overlapping path) for exclusive-over-shared notices
    shared_holders: dict[str, tuple[Claim, str]] = field(default_factory=dict)


def normalize_paths(raw_paths: list[str]) -> list[str]:
    if not raw_paths:
        raise Invalid("at least one path is required")
    if len(raw_paths) > MAX_PATHS_PER_CLAIM:
        raise Invalid(f"at most {MAX_PATHS_PER_CLAIM} paths per claim")
    try:
        normalized = [normalize_path(p) for p in raw_paths]
    except InvalidPath as exc:
        raise Invalid(str(exc)) from exc
    return list(dict.fromkeys(normalized))


def _holder(agent: Agent | None) -> dict[str, Any]:
    if agent is None:
        return {"agent": None, "human": None, "tool": None, "label": None}
    return {"agent": agent.id, "human": agent.human_name, "tool": agent.tool, "label": agent.label}


def _analyze(uow: UnitOfWork, project_id: str, agent_id: str, paths: list[str], mode: str,
             others: list[Claim]) -> _Analysis:
    result = _Analysis()
    patterns = project_service.protected_patterns(uow, project_id)
    agents: dict[str, Agent | None] = {}

    def agent_of(claim: Claim) -> Agent | None:
        if claim.agent_id not in agents:
            agents[claim.agent_id] = uow.agents.get(claim.agent_id)
        return agents[claim.agent_id]

    shared_warn: dict[str, set[str]] = {}
    for p in paths:
        for other in others:
            if other.agent_id == agent_id:
                continue
            for held in other.paths:
                if not overlaps(p, held.path):
                    continue
                if other.status == "stale":
                    result.takeovers[other.id] = other
                    continue
                if mode == "exclusive" and held.mode == "exclusive":
                    result.conflicts.append({
                        "path": p,
                        "held_path": held.path,
                        "claim_id": other.id,
                        "held_by": _holder(agent_of(other)),
                        "intent": other.intent,
                        "task": other.task,
                        "branch": other.branch,
                        "lease_expires_at": other.lease_expires_at,
                    })
                elif mode == "exclusive" and held.mode == "shared":
                    shared_warn.setdefault(p, set()).add(other.agent_id)
                    result.shared_holders.setdefault(other.id, (other, p))
                elif mode == "shared" and held.mode == "exclusive":
                    holder = agent_of(other)
                    result.warnings.append({
                        "kind": "held_exclusive",
                        "path": p,
                        "held_by": _holder(holder),
                        "intent": other.intent,
                    })
        if project_service.protected_matches(p, patterns):
            result.protected.append(p)
    for p, agent_ids in shared_warn.items():
        result.warnings.append({"kind": "shared_dependents", "path": p, "agents": sorted(agent_ids)})
    return result


def _suggestion(conflicts: list[dict[str, Any]]) -> str:
    humans = sorted({c["held_by"]["human"] for c in conflicts if c["held_by"]["human"]})
    who = ", ".join(humans) or "the holder"
    return f"Work on a non-overlapping task or ask {who} before editing."


def _merge_paths(existing: list[ClaimPath], paths: list[str], mode: str) -> list[ClaimPath]:
    merged = {p.path: p.mode for p in existing}
    for p in paths:
        # Exclusive wins: re-claiming as shared never downgrades an exclusive hold.
        if merged.get(p) != "exclusive":
            merged[p] = mode
    return [ClaimPath(path, m) for path, m in sorted(merged.items())]


def _lease_for(project, requested: int | None) -> int:
    if requested is None:
        return project_service.lease_seconds(project)
    if not project_service.MIN_LEASE_SECONDS <= requested <= project_service.MAX_LEASE_SECONDS:
        raise Invalid("lease_seconds out of range")
    return requested


def claim(ctx: ServiceContext, caller: Caller, req: ClaimInput) -> dict[str, Any]:
    if not caller.agent_id or not caller.project_id:
        raise Invalid("claims require an agent session")
    if req.mode not in MODES:
        raise Invalid(f"mode must be one of {MODES}")
    if not req.intent or not req.intent.strip():
        raise Invalid("intent is required")
    paths = normalize_paths(req.paths)

    with ctx.storage.write() as uow:
        now = ctx.now()
        project = project_service.get_project(uow, caller.project_id)
        lease = _lease_for(project, req.lease_seconds)
        lease_service.sweep(uow, project.id, now)
        agent = uow.agents.get(caller.agent_id)
        if agent is None:
            raise NotFound("agent session not found")

        live = uow.claims.list(project.id, statuses=("active", "stale"))
        analysis = _analyze(uow, project.id, agent.id, paths, req.mode, live)
        path_modes = [{"path": p, "mode": req.mode} for p in paths]

        if analysis.conflicts:
            attempt_id = new_id("ca")
            event_service.emit(uow, now, project.id, "claim.contested", {
                "attempt_id": attempt_id, "agent_id": agent.id, "human": agent.human_name,
                "tool": agent.tool, "paths": path_modes, "intent": req.intent, "task": req.task,
                "branch": req.branch, "base_sha": req.base_sha, "conflicts": analysis.conflicts,
            }, agent_id=agent.id)
            return {
                "status": "contested",
                "claim_id": None,
                "attempt_id": attempt_id,
                "conflicts": analysis.conflicts,
                "warnings": analysis.warnings,
                "suggestion": _suggestion(analysis.conflicts),
            }

        if analysis.protected:
            pending = Claim(
                id=new_id("c"), project_id=project.id, agent_id=agent.id, branch=req.branch,
                base_sha=req.base_sha, task=req.task, intent=req.intent, status="pending_approval",
                lease_expires_at=add_seconds(now, lease), created_at=now, lease_seconds=lease,
                paths=[ClaimPath(p, req.mode) for p in paths],
            )
            uow.claims.add(pending)
            event_service.emit(uow, now, project.id, "claim.approval_requested", {
                "claim": event_service.claim_snapshot(pending, agent),
                "protected_paths": analysis.protected,
            }, agent_id=agent.id, claim_id=pending.id)
            return {
                "status": "needs_approval",
                "claim_id": pending.id,
                "conflicts": [],
                "warnings": analysis.warnings,
                "protected_paths": analysis.protected,
                "suggestion": "Protected paths need a human to approve this claim on the dashboard.",
            }

        result_claim = _grant(uow, now, project.id, agent, req, paths, lease, analysis)
        status = "granted_with_warnings" if analysis.warnings else "granted"
        return {
            "status": status,
            "claim_id": result_claim.id,
            "conflicts": [],
            "warnings": analysis.warnings,
            "lease_expires_at": result_claim.lease_expires_at,
            "paths": [{"path": p.path, "mode": p.mode} for p in result_claim.paths],
            "suggestion": None,
        }


def _grant(uow: UnitOfWork, now: str, project_id: str, agent: Agent, req: ClaimInput,
           paths: list[str], lease: int, analysis: _Analysis, forced_by: str | None = None) -> Claim:
    for stale in analysis.takeovers.values():
        stale.status = "abandoned"
        uow.claims.update(stale)
        event_service.emit(uow, now, project_id, "claim.abandoned",
                           {"claim_id": stale.id, "reason": "lease expired; taken over", "by": agent.id},
                           agent_id=stale.agent_id, claim_id=stale.id)
        notice_service.create(
            uow, now, project_id, stale.agent_id, "claim_taken_over",
            f"Your stale claim {stale.id} was taken over by {agent.human_name} ({agent.tool}).",
            {"claim_id": stale.id, "by_agent": agent.id, "by_human": agent.human_name,
             "paths": [p.path for p in stale.paths], "intent": req.intent},
        )

    # Idempotent for the same agent: merge into its live claim on the same branch.
    own = [c for c in uow.claims.list(project_id, statuses=("active", "stale"), agent_id=agent.id)
           if c.branch == req.branch and c.forced_by is None]
    if own and forced_by is None:
        target = own[0]
        target.paths = _merge_paths(target.paths, paths, req.mode)
        target.status = "active"
        target.intent = req.intent
        if req.task:
            target.task = req.task
        if req.base_sha and not target.base_sha:
            target.base_sha = req.base_sha
        target.lease_seconds = lease
        target.lease_expires_at = add_seconds(now, lease)
        uow.claims.update(target)
        uow.claims.set_paths(target.id, target.paths)
        event_service.emit(uow, now, project_id, "claim.renewed", {
            "claim_id": target.id, "lease_expires_at": target.lease_expires_at,
            "claim": event_service.claim_snapshot(target, agent),
        }, agent_id=agent.id, claim_id=target.id)
        result = target
    else:
        result = Claim(
            id=new_id("c"), project_id=project_id, agent_id=agent.id, branch=req.branch,
            base_sha=req.base_sha, task=req.task, intent=req.intent, status="active",
            lease_expires_at=add_seconds(now, lease), created_at=now, lease_seconds=lease,
            forced_by=forced_by, paths=[ClaimPath(p, req.mode) for p in paths],
        )
        uow.claims.add(result)
        if forced_by is None:
            event_service.emit(uow, now, project_id, "claim.created", {
                "claim": event_service.claim_snapshot(result, agent), "warnings": analysis.warnings,
            }, agent_id=agent.id, claim_id=result.id)

    for other, path in analysis.shared_holders.values():
        notice_service.create(
            uow, now, project_id, other.agent_id, "claim_overlap",
            f"{agent.human_name} ({agent.tool}) claimed {path} exclusively; you depend on it.",
            {"path": path, "claim_id": result.id, "by_agent": agent.id, "by_human": agent.human_name,
             "intent": req.intent, "your_claim_id": other.id},
        )
    return result


def check(ctx: ServiceContext, caller: Caller, raw_paths: list[str]) -> dict[str, Any]:
    """Cheap "may I touch this?" with exclusive intent; writes nothing but the lease sweep."""
    if not caller.project_id:
        raise Invalid("check requires a project")
    paths = normalize_paths(raw_paths)
    with ctx.storage.write() as uow:
        now = ctx.now()
        lease_service.sweep(uow, caller.project_id, now)
        patterns = project_service.protected_patterns(uow, caller.project_id)
        live = uow.claims.list(caller.project_id, statuses=("active",))
        held_by: list[dict[str, Any]] = []
        protected: list[str] = []
        allowed = True
        for p in paths:
            own_cover = False
            for c in live:
                for held in c.paths:
                    if not overlaps(p, held.path):
                        continue
                    if c.agent_id == caller.agent_id:
                        own_cover = True
                        continue
                    agent = uow.agents.get(c.agent_id)
                    held_by.append({"path": p, "held_path": held.path, "mode": held.mode,
                                    "claim_id": c.id, "intent": c.intent, **_holder(agent),
                                    "lease_expires_at": c.lease_expires_at})
                    if held.mode == "exclusive":
                        allowed = False
            if project_service.protected_matches(p, patterns):
                protected.append(p)
                if not own_cover:
                    allowed = False
        return {"allowed": allowed, "held_by": held_by, "protected": protected}


def release(ctx: ServiceContext, caller: Caller, claim_id: str, summary: str = "") -> dict[str, Any]:
    with ctx.storage.write() as uow:
        now = ctx.now()
        claim_row = uow.claims.get(claim_id)
        if claim_row is None:
            raise NotFound(f"claim {claim_id} not found")
        agent = uow.agents.get(claim_row.agent_id)
        is_owner = agent is not None and agent.human_id == caller.human_id
        if not is_owner and not caller.is_admin:
            raise Forbidden("only the claim owner or an admin can release this claim")
        if claim_row.status in ("done", "abandoned"):
            return {"ok": True, "status": claim_row.status, "already": True}
        claim_row.released_at = now
        if is_owner:
            claim_row.status = "done"
            claim_row.summary = summary or claim_row.summary
            uow.claims.update(claim_row)
            event_service.emit(uow, now, claim_row.project_id, "claim.released",
                               {"claim_id": claim_id, "summary": summary or None},
                               agent_id=claim_row.agent_id, claim_id=claim_id)
        else:
            claim_row.status = "abandoned"
            claim_row.summary = summary or f"released by admin {caller.human_name}"
            uow.claims.update(claim_row)
            event_service.emit(uow, now, claim_row.project_id, "claim.abandoned",
                               {"claim_id": claim_id, "reason": "released by admin", "by": caller.human_id},
                               agent_id=claim_row.agent_id, claim_id=claim_id)
            notice_service.create(uow, now, claim_row.project_id, claim_row.agent_id, "info",
                                  f"Admin {caller.human_name} released your claim {claim_id}.",
                                  {"claim_id": claim_id})
    ctx.analysis.enqueue("honesty", project_id=claim_row.project_id, claim_id=claim_id)
    return {"ok": True, "status": claim_row.status}


def approve(ctx: ServiceContext, caller: Caller, claim_id: str) -> dict[str, Any]:
    if not caller.is_admin:
        raise Forbidden("approval requires an admin")
    with ctx.storage.write() as uow:
        now = ctx.now()
        pending = uow.claims.get(claim_id)
        if pending is None:
            raise NotFound(f"claim {claim_id} not found")
        if pending.status == "active" and pending.approved_by:
            return {"ok": True, "status": "active", "already": True}
        if pending.status != "pending_approval":
            raise Conflict(f"claim {claim_id} is {pending.status}, not pending approval")
        lease_service.sweep(uow, pending.project_id, now)
        live = uow.claims.list(pending.project_id, statuses=("active", "stale"))
        live = [c for c in live if c.id != pending.id]
        conflicts: list[dict[str, Any]] = []
        for cp in pending.paths:
            a = _analyze(uow, pending.project_id, pending.agent_id, [cp.path], cp.mode, live)
            conflicts += a.conflicts
        if conflicts:
            raise Conflict("approving would conflict with an active exclusive claim", conflicts=conflicts)
        pending.status = "active"
        pending.approved_by = caller.human_id
        pending.lease_expires_at = add_seconds(now, pending.lease_seconds)
        uow.claims.update(pending)
        agent = uow.agents.get(pending.agent_id)
        assert agent is not None
        event_service.emit(uow, now, pending.project_id, "claim.approved", {
            "claim": event_service.claim_snapshot(pending, agent), "approved_by": caller.human_name,
        }, agent_id=pending.agent_id, claim_id=pending.id)
        notice_service.create(uow, now, pending.project_id, pending.agent_id, "approval",
                              f"{caller.human_name} approved your claim {claim_id} on protected paths.",
                              {"claim_id": claim_id})
        return {"ok": True, "status": "active", "lease_expires_at": pending.lease_expires_at}


def force(ctx: ServiceContext, caller: Caller, attempt_id: str) -> dict[str, Any]:
    """Grant a contested attempt despite conflicts. Never allowed on protected paths."""
    if not caller.is_admin:
        raise Forbidden("force requires an admin")
    with ctx.storage.write() as uow:
        now = ctx.now()
        attempt = None
        for project in uow.projects.list():
            for event in uow.events.by_type(project.id, "claim.contested", limit=1000):
                if event.payload.get("attempt_id") == attempt_id:
                    attempt = event
                    break
            if attempt:
                break
        if attempt is None:
            raise NotFound(f"contested attempt {attempt_id} not found")
        p = attempt.payload
        project = project_service.get_project(uow, attempt.project_id)
        agent = uow.agents.get(p["agent_id"])
        if agent is None:
            raise NotFound("agent of the contested attempt no longer exists")
        for forced in uow.events.by_type(project.id, "claim.forced", limit=1000):
            if forced.payload.get("attempt_id") == attempt_id:
                return {"ok": True, "claim_id": forced.payload["claim"]["id"], "already": True}
        paths = [pm["path"] for pm in p["paths"]]
        mode = p["paths"][0]["mode"] if p["paths"] else "exclusive"
        patterns = project_service.protected_patterns(uow, project.id)
        if any(project_service.protected_matches(path, patterns) for path in paths):
            raise Forbidden("protected paths cannot be forced; approve a claim instead")
        lease_service.sweep(uow, project.id, now)
        live = uow.claims.list(project.id, statuses=("active", "stale"))
        analysis = _analyze(uow, project.id, agent.id, paths, mode, live)
        req = ClaimInput(paths=paths, intent=p["intent"], task=p.get("task") or "", mode=mode,
                         branch=p.get("branch"), base_sha=p.get("base_sha"))
        lease = project_service.lease_seconds(project)
        forced_claim = _grant(uow, now, project.id, agent, req, paths, lease, analysis,
                              forced_by=caller.human_id)
        overridden = sorted({c["claim_id"] for c in analysis.conflicts})
        event_service.emit(uow, now, project.id, "claim.forced", {
            "claim": event_service.claim_snapshot(forced_claim, agent), "forced_by": caller.human_name,
            "attempt_id": attempt_id, "overridden_claims": overridden,
        }, agent_id=agent.id, claim_id=forced_claim.id)
        for c in analysis.conflicts:
            notice_service.create(
                uow, now, project.id, c["held_by"]["agent"], "claim_overlap",
                f"Admin {caller.human_name} forced a claim on {c['path']} for {agent.human_name} "
                f"({agent.tool}) despite your exclusive claim.",
                {"path": c["path"], "claim_id": forced_claim.id, "your_claim_id": c["claim_id"],
                 "forced_by": caller.human_name},
            )
        notice_service.create(uow, now, project.id, agent.id, "info",
                              f"Admin {caller.human_name} forced your contested claim {forced_claim.id}.",
                              {"claim_id": forced_claim.id, "attempt_id": attempt_id})
        return {"ok": True, "claim_id": forced_claim.id}
