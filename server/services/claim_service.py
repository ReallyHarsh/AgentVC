"""The claim engine. Check-and-claim runs in one serialized transaction."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from server.services import event_service, lease_service, notice_service, project_service
from server.services.common import (
    BadRequest, Caller, Conflict, Forbidden, Invalid, NotFound, ServiceContext, add_seconds, new_id,
)
from server.services.paths import InvalidPath, is_dir_prefix, normalize_path, overlaps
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
    context: dict[str, Any] | None = None


def _normalize_context(
    raw: dict[str, Any] | None,
    now: str,
    base: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not raw and base is None:
        return None
    ctx_out: dict[str, Any] = dict(base or {})
    if raw:
        summary = (raw.get("working_summary") or "").strip()
        if summary:
            ctx_out["working_summary"] = summary[:4000]
        if "symbols" in raw and raw["symbols"]:
            cleaned = list(dict.fromkeys(s.strip() for s in raw["symbols"] if isinstance(s, str) and s.strip()))
            if cleaned:
                ctx_out["symbols"] = cleaned[:100]
        assumptions = (raw.get("assumptions") or "").strip()
        if assumptions:
            ctx_out["assumptions"] = assumptions[:2000]
        progress = raw.get("progress")
        if progress:
            ctx_out["progress"] = str(progress)
    if not ctx_out:
        return None
    ctx_out["updated_at"] = now
    return ctx_out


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
                        "holder_context": other.context,
                    })
                elif mode == "exclusive" and held.mode in ("shared", "inferred_shared"):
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
    ctx_hints: list[str] = []
    for c in conflicts:
        hc = c.get("holder_context") or {}
        syms = hc.get("symbols") or []
        if syms:
            ctx_hints.append(f"touching {', '.join(syms[:4])}")
        elif hc.get("working_summary"):
            ctx_hints.append(hc["working_summary"][:120])
    extra = f" (currently {ctx_hints[0]})" if ctx_hints else ""
    return (
        f"Work on a non-overlapping task, take a `shared` claim if you only depend on it, "
        f"or coordinate with {who}{extra} before editing."
    )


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


def _check_branch_and_scope(project, branch: str | None, paths: list[str], mode: str) -> str:
    clean_branch = (branch or "").strip() or None
    if clean_branch is None or clean_branch == project.default_branch:
        raise BadRequest(
            "cannot claim files on the default branch or detached HEAD",
            suggestion="Create and switch to a feature branch (e.g. git checkout -b feat/<task>) before claiming files.",
        )
    if mode == "exclusive":
        max_files = project_service.max_exclusive_files(project)
        disallow_top = project_service.disallow_top_level_dir_exclusive(project)
        top_dirs = [p for p in paths if is_dir_prefix(p) and p.count("/") == 1]
        if (disallow_top and top_dirs) or len(paths) > max_files:
            raise BadRequest(
                "exclusive claim is too broad",
                suggestion=f"Claim specific files or narrower subdirectories (<= {max_files} files) instead of a top-level directory.",
            )
    return clean_branch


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
        branch = _check_branch_and_scope(project, req.branch, paths, req.mode)
        lease = _lease_for(project, req.lease_seconds)
        lease_service.sweep(uow, project.id, now)
        agent = uow.agents.get(caller.agent_id)
        if agent is None:
            raise NotFound("agent session not found")
        if caller.paused or agent.paused_at:
            unread = notice_service.unread_summary(uow, agent.id)
            raise Forbidden(
                f"agent session {agent.id} is paused by admin {agent.paused_by or 'operator'}"
                f"{': ' + agent.paused_reason if agent.paused_reason else ''}; check inbox for directives",
                paused=True,
                unread_notices=unread,
                priority_directives=notice_service.priority_directives(unread),
            )

        live = uow.claims.list(project.id, statuses=("active", "stale"))
        analysis = _analyze(uow, project.id, agent.id, paths, req.mode, live)
        path_modes = [{"path": p, "mode": req.mode} for p in paths]

        if analysis.conflicts:
            contested = Claim(
                id=new_id("c"), project_id=project.id, agent_id=agent.id, branch=branch,
                base_sha=req.base_sha, task=req.task, intent=req.intent, status="contested",
                lease_expires_at=add_seconds(now, lease), created_at=now, lease_seconds=lease,
                paths=[ClaimPath(p, req.mode) for p in paths],
            )
            uow.claims.add(contested)
            event_service.emit(uow, now, project.id, "claim.contested", {
                "attempt_id": contested.id, "claim_id": contested.id,
                "agent_id": agent.id, "human": agent.human_name,
                "tool": agent.tool, "paths": path_modes, "intent": req.intent, "task": req.task,
                "branch": branch, "base_sha": req.base_sha, "conflicts": analysis.conflicts,
            }, agent_id=agent.id, claim_id=contested.id)
            unread = notice_service.unread_summary(uow, agent.id)
            return {
                "status": "contested",
                "claim_id": contested.id,
                "attempt_id": contested.id,
                "conflicts": analysis.conflicts,
                "warnings": analysis.warnings,
                "suggestion": _suggestion(analysis.conflicts),
                "unread_notices": unread,
                "priority_directives": notice_service.priority_directives(unread),
            }

        if analysis.protected:
            pending = Claim(
                id=new_id("c"), project_id=project.id, agent_id=agent.id, branch=branch,
                base_sha=req.base_sha, task=req.task, intent=req.intent, status="pending_approval",
                lease_expires_at=add_seconds(now, lease), created_at=now, lease_seconds=lease,
                context=_normalize_context(req.context, now),
                paths=[ClaimPath(p, req.mode) for p in paths],
            )
            uow.claims.add(pending)
            event_service.emit(uow, now, project.id, "claim.approval_requested", {
                "claim": event_service.claim_snapshot(pending, agent),
                "protected_paths": analysis.protected,
            }, agent_id=agent.id, claim_id=pending.id)
            unread = notice_service.unread_summary(uow, agent.id)
            return {
                "status": "needs_approval",
                "claim_id": pending.id,
                "conflicts": [],
                "warnings": analysis.warnings,
                "protected_paths": analysis.protected,
                "suggestion": "Protected paths need a human to approve this claim on the dashboard.",
                "unread_notices": unread,
                "priority_directives": notice_service.priority_directives(unread),
            }

        req_with_branch = ClaimInput(
            paths=req.paths, intent=req.intent, task=req.task, mode=req.mode,
            branch=branch, base_sha=req.base_sha, lease_seconds=req.lease_seconds,
            context=req.context,
        )
        result_claim = _grant(uow, now, project.id, agent, req_with_branch, paths, lease, analysis)
        status = "granted_with_warnings" if analysis.warnings else "granted"
        unread = notice_service.unread_summary(uow, agent.id)
        out = {
            "status": status,
            "claim_id": result_claim.id,
            "conflicts": [],
            "warnings": analysis.warnings,
            "lease_expires_at": result_claim.lease_expires_at,
            "paths": [{"path": p.path, "mode": p.mode} for p in result_claim.paths],
            "context": result_claim.context,
            "suggestion": None,
            "unread_notices": unread,
            "priority_directives": notice_service.priority_directives(unread),
        }
    if req.mode == "exclusive" and any(p.endswith(".py") or is_dir_prefix(p) for p in paths):
        ctx.analysis.enqueue("deps", project_id=project.id, claim_id=result_claim.id)
    return out


def _abandon_stale_takeovers(
    uow: UnitOfWork, now: str, project_id: str, agent: Agent, intent: str, takeovers: dict[str, Claim]
) -> None:
    for stale in takeovers.values():
        stale.status = "abandoned"
        stale.released_at = now
        uow.claims.update(stale)
        event_service.emit(uow, now, project_id, "claim.abandoned",
                           {"claim_id": stale.id, "reason": "lease expired; taken over", "by": agent.id},
                           agent_id=stale.agent_id, claim_id=stale.id)
        notice_service.create(
            uow, now, project_id, stale.agent_id, "claim_taken_over",
            f"Your stale claim {stale.id} was taken over by {agent.human_name} ({agent.tool}).",
            {"claim_id": stale.id, "by_agent": agent.id, "by_human": agent.human_name,
             "paths": [p.path for p in stale.paths], "intent": intent},
        )


def _notify_shared_holders(
    uow: UnitOfWork, now: str, project_id: str, agent: Agent, claim_id: str, intent: str,
    shared_holders: dict[str, tuple[Claim, str]],
) -> None:
    for other, path in shared_holders.values():
        notice_service.create(
            uow, now, project_id, other.agent_id, "claim_overlap",
            f"{agent.human_name} ({agent.tool}) claimed {path} exclusively; you depend on it.",
            {"path": path, "claim_id": claim_id, "by_agent": agent.id, "by_human": agent.human_name,
             "intent": intent, "your_claim_id": other.id},
        )


def _grant(uow: UnitOfWork, now: str, project_id: str, agent: Agent, req: ClaimInput,
           paths: list[str], lease: int, analysis: _Analysis, forced_by: str | None = None) -> Claim:
    _abandon_stale_takeovers(uow, now, project_id, agent, req.intent, analysis.takeovers)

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
        if req.context:
            target.context = _normalize_context(req.context, now, base=target.context)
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
            forced_by=forced_by, context=_normalize_context(req.context, now),
            paths=[ClaimPath(p, req.mode) for p in paths],
        )
        uow.claims.add(result)
        if forced_by is None:
            event_service.emit(uow, now, project_id, "claim.created", {
                "claim": event_service.claim_snapshot(result, agent), "warnings": analysis.warnings,
            }, agent_id=agent.id, claim_id=result.id)

    _notify_shared_holders(uow, now, project_id, agent, result.id, req.intent, analysis.shared_holders)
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
                                    "lease_expires_at": c.lease_expires_at,
                                    "holder_context": c.context})
                    if held.mode == "exclusive":
                        allowed = False
            if project_service.protected_matches(p, patterns):
                protected.append(p)
                if not own_cover:
                    allowed = False
        unread = notice_service.unread_summary(uow, caller.agent_id)
        if caller.paused:
            allowed = False
        return {"allowed": allowed, "held_by": held_by, "protected": protected,
                "paused": caller.paused, "unread_notices": unread,
                "priority_directives": notice_service.priority_directives(unread)}


def release(ctx: ServiceContext, caller: Caller, claim_id: str, summary: str = "",
            context: dict[str, Any] | None = None) -> dict[str, Any]:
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
            unread = notice_service.unread_summary(uow, caller.agent_id)
            return {"ok": True, "status": claim_row.status, "already": True,
                    "unread_notices": unread,
                    "priority_directives": notice_service.priority_directives(unread)}
        claim_row.released_at = now
        if context:
            claim_row.context = _normalize_context(context, now, base=claim_row.context)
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
        unread = notice_service.unread_summary(uow, caller.agent_id)
    ctx.analysis.enqueue("honesty", project_id=claim_row.project_id, claim_id=claim_id)
    return {"ok": True, "status": claim_row.status, "unread_notices": unread,
            "priority_directives": notice_service.priority_directives(unread)}


def update_context(
    ctx: ServiceContext,
    caller: Caller,
    claim_id: str,
    raw_context: dict[str, Any],
) -> dict[str, Any]:
    """Update working context on an active/pending claim and notify dependent agents."""
    if not caller.agent_id or not caller.project_id:
        raise Invalid("updating context requires an agent session")
    if caller.paused:
        raise Forbidden("agent session is paused by an admin; check inbox for directives")
    with ctx.storage.write() as uow:
        now = ctx.now()
        claim_row = uow.claims.get(claim_id)
        if claim_row is None:
            raise NotFound(f"claim {claim_id} not found")
        if claim_row.agent_id != caller.agent_id:
            raise Forbidden("only the claim owner can update its working context")
        if claim_row.status not in ("active", "pending_approval"):
            raise Conflict(f"cannot update context on {claim_row.status} claim {claim_id}")
        prev = claim_row.context or {}
        merged = _normalize_context(raw_context, now, base=prev)
        if merged is None:
            raise Invalid("at least one context field (working_summary, symbols, assumptions, progress) is required")
        claim_row.context = merged
        uow.claims.update(claim_row)
        paths = [p.path for p in claim_row.paths]
        event_service.emit(uow, now, claim_row.project_id, "claim.context_updated", {
            "claim_id": claim_id, "context": merged, "paths": paths,
        }, agent_id=caller.agent_id, claim_id=claim_id)

        # Notify dependent (shared / inferred_shared) holders if symbols or assumptions changed.
        assumptions_changed = merged.get("assumptions") and merged.get("assumptions") != prev.get("assumptions")
        symbols_changed = merged.get("symbols") and merged.get("symbols") != prev.get("symbols")
        if assumptions_changed or symbols_changed:
            agent = uow.agents.get(caller.agent_id)
            who_str = f"{agent.human_name} ({agent.tool})" if agent else caller.human_name
            others = uow.claims.list(claim_row.project_id, statuses=("active",))
            notified: set[str] = set()
            for other in others:
                if other.agent_id == caller.agent_id or other.agent_id in notified:
                    continue
                hit = [op.path for op in other.paths for p in paths if overlaps(op.path, p)]
                if not hit:
                    continue
                notified.add(other.agent_id)
                note_parts = []
                if merged.get("symbols"):
                    note_parts.append(f"symbols: {', '.join(merged['symbols'][:6])}")
                if merged.get("assumptions"):
                    note_parts.append(f"note: {merged['assumptions']}")
                notice_service.create(
                    uow, now, claim_row.project_id, other.agent_id, "info",
                    f"{who_str} updated context on {', '.join(sorted(set(hit)))} ({'; '.join(note_parts)}).",
                    {"claim_id": claim_id, "paths": sorted(set(hit)), "context": merged},
                )
        unread = notice_service.unread_summary(uow, caller.agent_id)
        return {
            "ok": True,
            "claim_id": claim_id,
            "context": merged,
            "unread_notices": unread,
            "priority_directives": notice_service.priority_directives(unread),
        }


def approve(ctx: ServiceContext, caller: Caller, claim_id: str) -> dict[str, Any]:
    if not caller.is_admin:
        raise Forbidden("approval requires an admin")
    conflict_details: list[dict[str, Any]] | None = None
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
            pending.status = "contested"
            uow.claims.update(pending)
            agent = uow.agents.get(pending.agent_id)
            event_service.emit(uow, now, pending.project_id, "claim.contested", {
                "attempt_id": pending.id, "claim_id": pending.id,
                "agent_id": pending.agent_id,
                "human": agent.human_name if agent else "",
                "tool": agent.tool if agent else "",
                "paths": [{"path": p.path, "mode": p.mode} for p in pending.paths],
                "intent": pending.intent, "task": pending.task,
                "branch": pending.branch, "base_sha": pending.base_sha,
                "conflicts": conflicts,
            }, agent_id=pending.agent_id, claim_id=pending.id)
            conflict_details = conflicts
        else:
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
    assert conflict_details is not None
    raise Conflict("approving would conflict with an active exclusive claim", conflicts=conflict_details)


def force(ctx: ServiceContext, caller: Caller, claim_id: str) -> dict[str, Any]:
    """Grant a contested claim, abandoning displaced overlapping exclusive claims. Never allowed on protected paths."""
    if not caller.is_admin:
        raise Forbidden("force requires an admin")
    with ctx.storage.write() as uow:
        now = ctx.now()
        contested = uow.claims.get(claim_id)
        if contested is None:
            raise NotFound(f"contested claim {claim_id} not found")
        if contested.status == "active" and contested.forced_by:
            return {"ok": True, "claim_id": contested.id, "already": True}
        if contested.status != "contested":
            raise Conflict(f"claim {claim_id} is {contested.status}, not contested")
        project = project_service.get_project(uow, contested.project_id)
        agent = uow.agents.get(contested.agent_id)
        if agent is None:
            raise NotFound("agent of the contested claim no longer exists")
        paths = [cp.path for cp in contested.paths]
        mode = contested.paths[0].mode if contested.paths else "exclusive"
        patterns = project_service.protected_patterns(uow, project.id)
        if any(project_service.protected_matches(path, patterns) for path in paths):
            raise Forbidden("protected paths cannot be forced; approve a claim instead")

        lease_service.sweep(uow, project.id, now)
        live = uow.claims.list(project.id, statuses=("active", "stale"))
        analysis = _analyze(uow, project.id, agent.id, paths, mode, live)

        _abandon_stale_takeovers(uow, now, project.id, agent, contested.intent, analysis.takeovers)

        # Abandon displaced active exclusive claims and notify their owners
        displaced_ids = sorted({c["claim_id"] for c in analysis.conflicts})
        displaced_paths: dict[str, list[str]] = {}
        for c in analysis.conflicts:
            displaced_paths.setdefault(c["claim_id"], []).append(c["path"])
        for other_id in displaced_ids:
            other = uow.claims.get(other_id)
            if other is None or other.status != "active":
                continue
            other.status = "abandoned"
            other.released_at = now
            other.summary = other.summary or f"forced override by admin {caller.human_name}"
            uow.claims.update(other)
            event_service.emit(uow, now, project.id, "claim.abandoned",
                               {"claim_id": other.id, "reason": f"forced override by admin {caller.human_name}",
                                "by": caller.human_id},
                               agent_id=other.agent_id, claim_id=other.id)
            notice_service.create(
                uow, now, project.id, other.agent_id, "claim_taken_over",
                f"Admin {caller.human_name} forced a claim on {', '.join(displaced_paths[other.id])} "
                f"for {agent.human_name} ({agent.tool}); your claim {other.id} was abandoned.",
                {"claim_id": other.id, "by_claim_id": contested.id, "by_agent": agent.id,
                 "by_human": agent.human_name, "paths": displaced_paths[other.id],
                 "forced_by": caller.human_name},
            )

        lease = contested.lease_seconds or project_service.lease_seconds(project)
        contested.status = "active"
        contested.forced_by = caller.human_id
        contested.lease_expires_at = add_seconds(now, lease)
        uow.claims.update(contested)

        event_service.emit(uow, now, project.id, "claim.forced", {
            "claim": event_service.claim_snapshot(contested, agent), "forced_by": caller.human_name,
            "attempt_id": contested.id, "overridden_claims": displaced_ids,
        }, agent_id=agent.id, claim_id=contested.id)
        _notify_shared_holders(uow, now, project.id, agent, contested.id, contested.intent, analysis.shared_holders)
        notice_service.create(uow, now, project.id, agent.id, "info",
                              f"Admin {caller.human_name} forced your contested claim {contested.id}.",
                              {"claim_id": contested.id, "attempt_id": contested.id})
        return {"ok": True, "claim_id": contested.id}
