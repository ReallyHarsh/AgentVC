"""Claim-honesty score (README 11.2): claimed paths versus files actually changed.

This measures ledger accuracy, not the agent: it is never presented as a verdict.
"""

from __future__ import annotations

import logging
from typing import Any

from server.gitmirror import GitError, GitMirror
from server.services import agent_service, event_service
from server.services.common import ServiceContext
from server.services.paths import covers
from server.storage.interfaces import HonestyRecord

log = logging.getLogger("avcs.honesty")


def touched_files(mirror: GitMirror, project_id: str, branch: str, base_sha: str | None,
                  default_branch: str) -> list[str] | None:
    if not mirror.has_branch(project_id, branch):
        return None
    head = f"refs/heads/{branch}"
    if branch != default_branch and mirror.has_branch(project_id, default_branch):
        default_ref = f"refs/heads/{default_branch}"
        mb = mirror.merge_base(project_id, default_ref, head)
        head_sha = mirror.run(project_id, "rev-parse", "--verify", "--quiet", head, check=False).stdout.strip()
        # Only use default...branch while branch still has commits ahead of default_branch;
        # after PR merge (mb == head_sha), fall back to base_sha..branch so scores stay accurate.
        if mb and head_sha and mb != head_sha:
            return mirror.changed_files_three_dot(project_id, default_ref, head)
    base = base_sha if mirror.commit_exists(project_id, base_sha) else None
    if base is None:
        return None
    return mirror.changed_files(project_id, base, head)


def score(claimed: list[str], touched: list[str]) -> tuple[float, list[str]]:
    undeclared = [f for f in touched if not any(covers(c, f) for c in claimed)]
    precision = 1.0 if not touched else (len(touched) - len(undeclared)) / len(touched)
    return round(precision, 4), undeclared


def score_claim(ctx: ServiceContext, mirror: GitMirror, project_id: str, claim_id: str) -> dict[str, Any] | None:
    with ctx.storage.read() as uow:
        project = uow.projects.get(project_id)
        claim = uow.claims.get(claim_id)
    if project is None or claim is None or not claim.branch:
        return None
    try:
        touched = touched_files(mirror, project_id, claim.branch, claim.base_sha, project.default_branch)
    except (GitError, OSError) as exc:
        log.warning("honesty for %s failed: %s", claim_id, exc)
        return None
    if touched is None:
        return None
    claimed = [p.path for p in claim.paths if p.mode != "inferred_shared"]
    precision, undeclared = score(claimed, touched)
    with ctx.storage.write() as uow:
        now = ctx.now()
        previous = uow.honesty.get(claim_id)
        uow.honesty.upsert(HonestyRecord(claim_id, claim.agent_id, claimed, touched, undeclared, precision, now))
        agent_score = agent_service.agent_score(uow, claim.agent_id)
        if undeclared and (previous is None or sorted(previous.undeclared) != sorted(undeclared)):
            event_service.emit(uow, now, project_id, "drift.detected", {
                "claim_id": claim_id, "agent_id": claim.agent_id, "undeclared": undeclared,
                "precision": precision, "agent_score": agent_score,
            }, agent_id=claim.agent_id, claim_id=claim_id)
    return {"claim_id": claim_id, "precision": precision, "touched": touched, "undeclared": undeclared,
            "agent_score": agent_score}


def score_branch(ctx: ServiceContext, mirror: GitMirror, project_id: str, branch: str) -> list[dict]:
    with ctx.storage.read() as uow:
        claims = uow.claims.list(project_id, statuses=("active", "stale"), branch=branch)
    results = [score_claim(ctx, mirror, project_id, c.id) for c in claims]
    return [r for r in results if r]
