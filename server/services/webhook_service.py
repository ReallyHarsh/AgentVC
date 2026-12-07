"""GitHub webhook handling (README section 8.4). Signature checks live in the route."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from server.services import contract_service, event_service, notice_service
from server.services.common import ServiceContext
from server.storage.interfaces import Project


def signature_valid(secret: str, body: bytes, header: str | None) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip())


def _repo_key(url: str | None) -> str | None:
    """Reduce https/ssh/git URLs and local paths to a comparable `host/owner/name` key."""
    if not url:
        return None
    u = url.strip().lower().replace("\\", "/")
    u = re.sub(r"\.git/?$", "", u).rstrip("/")
    u = re.sub(r"^[a-z+]+://", "", u)
    u = re.sub(r"^[^@/]+@", "", u)  # user@ in ssh or https URLs
    u = u.replace(":", "/", 1) if re.match(r"^[^/]+:[^/]", u) and not re.match(r"^[a-z]/", u) else u
    return u


def find_projects(ctx: ServiceContext, repository: dict[str, Any]) -> list[Project]:
    keys = {_repo_key(repository.get(k)) for k in ("clone_url", "html_url", "ssh_url", "git_url", "url")}
    full_name = (repository.get("full_name") or "").lower()
    keys.discard(None)
    with ctx.storage.read() as uow:
        projects = uow.projects.list()
    matches = []
    for p in projects:
        key = _repo_key(p.repo_url)
        if key and (key in keys or (full_name and key.endswith("/" + full_name))):
            matches.append(p)
    return matches


def _same_repository(head: dict[str, Any], repository: dict[str, Any]) -> bool:
    """True unless the PR head is known to live in another repository (a fork).

    GitHub sets `head.repo` to the fork, or to null when the fork was deleted.
    """
    if "repo" not in head:
        return True
    head_repo = head.get("repo") or {}
    if head_repo.get("id") is not None and repository.get("id") is not None:
        return head_repo["id"] == repository["id"]
    name = (head_repo.get("full_name") or "").lower()
    return bool(name) and name == (repository.get("full_name") or "").lower()


def _branch_from_ref(ref: str | None) -> str | None:
    if ref and ref.startswith("refs/heads/"):
        return ref[len("refs/heads/"):]
    return None


def _close_branch_claims(ctx: ServiceContext, project_id: str, branch: str, status: str,
                         reason: str) -> list[str]:
    changed = []
    with ctx.storage.write() as uow:
        now = ctx.now()
        statuses = ("active", "stale") if status == "done" else ("active",)
        for claim in uow.claims.list(project_id, statuses=statuses, branch=branch):
            claim.status = status
            claim.released_at = now
            if status == "done":
                claim.summary = claim.summary or reason
                uow.claims.update(claim)
                event_service.emit(uow, now, project_id, "claim.released",
                                   {"claim_id": claim.id, "summary": reason},
                                   agent_id=claim.agent_id, claim_id=claim.id)
            else:
                uow.claims.update(claim)
                event_service.emit(uow, now, project_id, "claim.abandoned",
                                   {"claim_id": claim.id, "reason": reason, "by": "github"},
                                   agent_id=claim.agent_id, claim_id=claim.id)
                notice_service.create(uow, now, project_id, claim.agent_id, "info",
                                      f"Your claim {claim.id} was abandoned: {reason}.",
                                      {"claim_id": claim.id, "branch": branch})
            changed.append(claim.id)
    return changed


def handle(ctx: ServiceContext, event: str, payload: dict[str, Any]) -> dict[str, Any]:
    repository = payload.get("repository") or {}
    projects = find_projects(ctx, repository)
    if event == "ping" or not projects:
        return {"ok": True, "event": event, "projects": [p.id for p in projects]}
    result: dict[str, Any] = {"ok": True, "event": event, "projects": [p.id for p in projects]}
    for project in projects:
        if event == "push":
            branch = _branch_from_ref(payload.get("ref"))
            if not branch:
                continue
            deleted = bool(payload.get("deleted"))
            with ctx.storage.write() as uow:
                event_service.emit(uow, ctx.now(), project.id, "webhook.push",
                                   {"branch": branch, "after": payload.get("after"), "deleted": deleted})
            if deleted:
                result["abandoned"] = _close_branch_claims(ctx, project.id, branch, "abandoned",
                                                           f"branch {branch} was deleted")
            else:
                result["committed"] = contract_service.mark_status(ctx, project.id, branch, "committed")
            ctx.analysis.enqueue("push", project_id=project.id, branch=branch)
        elif event == "pull_request":
            pr = payload.get("pull_request") or {}
            if payload.get("action") != "closed" or not pr.get("merged"):
                continue
            head = pr.get("head") or {}
            branch = head.get("ref")
            if not branch or not _same_repository(head, repository):
                continue  # a fork's branch name says nothing about this repository's claims
            with ctx.storage.write() as uow:
                event_service.emit(uow, ctx.now(), project.id, "webhook.merge",
                                   {"branch": branch, "pr_number": pr.get("number")})
            result["released"] = _close_branch_claims(ctx, project.id, branch, "done",
                                                      f"PR #{pr.get('number')} merged")
            result["merged"] = contract_service.mark_status(ctx, project.id, branch, "merged")
            for claim_id in result["released"]:
                ctx.analysis.enqueue("honesty", project_id=project.id, claim_id=claim_id)
            ctx.analysis.enqueue("refresh", project_id=project.id)
        elif event == "delete":
            if payload.get("ref_type") != "branch" or not payload.get("ref"):
                continue
            result["abandoned"] = _close_branch_claims(ctx, project.id, payload["ref"], "abandoned",
                                                       f"branch {payload['ref']} was deleted")
    return result
