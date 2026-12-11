"""Interface contracts: declare a change, then fan the blast radius out as notices."""

from __future__ import annotations

from typing import Any

from server.services import event_service, notice_service, project_service
from server.services.common import Caller, Forbidden, Invalid, NotFound, ServiceContext, new_id
from server.services.ledger_service import contract_dict
from server.services.paths import covers
from server.storage.interfaces import Contract

KINDS = ("signature", "route", "schema", "config", "other")


def declare(ctx: ServiceContext, caller: Caller, target: str, kind: str, before: str, after: str,
            claim_id: str | None = None, branch: str | None = None,
            new_symbol: str | None = None) -> dict[str, Any]:
    if not caller.agent_id or not caller.project_id:
        raise Invalid("declaring a contract requires an agent session")
    if caller.paused:
        raise Forbidden("agent session is paused by an admin; check inbox for directives")
    if kind not in KINDS:
        raise Invalid(f"kind must be one of {KINDS}")
    target = target.strip()
    if not target or "\x00" in target:
        raise Invalid("target is required")
    clean_new = new_symbol.strip() if new_symbol and new_symbol.strip() else None
    with ctx.storage.write() as uow:
        now = ctx.now()
        project_service.get_project(uow, caller.project_id)
        claim = None
        if claim_id:
            claim = uow.claims.get(claim_id)
            if claim is None:
                raise NotFound(f"claim {claim_id} not found")
            if claim.agent_id != caller.agent_id:
                raise Forbidden("contracts can only reference your own claim")
        else:
            mine = uow.claims.list(caller.project_id, statuses=("active",), agent_id=caller.agent_id)
            if branch:
                mine = [c for c in mine if c.branch == branch] or mine
            claim = mine[0] if mine else None
        contract = Contract(
            id=new_id("k"), project_id=caller.project_id, claim_id=claim.id if claim else None,
            agent_id=caller.agent_id, target=target, kind=kind, before_text=before or None,
            after_text=after or None, status="proposed", blast=None, created_at=now,
            branch=branch or (claim.branch if claim else None), new_symbol=clean_new,
        )
        uow.contracts.add(contract)
        event_service.emit(uow, now, caller.project_id, "contract.declared",
                           {"contract": event_service.contract_snapshot(contract)},
                           agent_id=caller.agent_id, claim_id=contract.claim_id)
        unread = notice_service.unread_summary(uow, caller.agent_id)
    ctx.analysis.enqueue("blast", project_id=contract.project_id, contract_id=contract.id)
    return {**contract_dict(contract), "unread_notices": unread,
            "priority_directives": notice_service.priority_directives(unread)}


def get(ctx: ServiceContext, contract_id: str) -> dict[str, Any]:
    with ctx.storage.read() as uow:
        contract = uow.contracts.get(contract_id)
        if contract is None:
            raise NotFound(f"contract {contract_id} not found")
        return contract_dict(contract)


def apply_blast(ctx: ServiceContext, contract_id: str, files: list[str], ref: str | None,
                method: str, error: str | None = None) -> dict[str, Any]:
    """Map referencing files to claims, notify affected agents and store the graph."""
    with ctx.storage.write() as uow:
        now = ctx.now()
        contract = uow.contracts.get(contract_id)
        if contract is None:
            raise NotFound(f"contract {contract_id} not found")
        files = sorted(set(files))
        live = uow.claims.list(contract.project_id, statuses=("active",))
        by_agent: dict[str, set[str]] = {}
        claimed_files: set[str] = set()
        for f in files:
            for c in live:
                if any(covers(p.path, f) for p in c.paths):
                    claimed_files.add(f)
                    by_agent.setdefault(c.agent_id, set()).add(f)
        author = uow.agents.get(contract.agent_id)
        author_claim = uow.claims.get(contract.claim_id) if contract.claim_id else None
        agents_out: list[dict[str, Any]] = []
        for agent_id, agent_files in sorted(by_agent.items()):
            agent = uow.agents.get(agent_id)
            if agent is None:
                continue
            agents_out.append({"agent_id": agent.id, "human": agent.human_name, "tool": agent.tool,
                               "files": sorted(agent_files)})
        unclaimed = [f for f in files if f not in claimed_files]
        blast = {
            "likely_impact": True,
            "note": "Heuristic name matching: likely impact, not a guarantee.",
            "ref": ref, "method": method, "error": error,
            "files": files, "agents": agents_out, "unclaimed_files": unclaimed,
            "author": {"agent_id": contract.agent_id,
                       "human": author.human_name if author else None,
                       "tool": author.tool if author else None},
        }
        contract.blast = blast
        uow.contracts.update(contract)
        event_service.emit(uow, now, contract.project_id, "contract.affected", {
            "contract_id": contract.id, "target": contract.target, "files": files, "agents": agents_out,
            "unclaimed_files": unclaimed, "ref": ref, "method": method, "error": error,
        }, agent_id=contract.agent_id, claim_id=contract.claim_id)
        for entry in agents_out:
            if entry["agent_id"] == contract.agent_id:
                continue
            rename_note = f" (renamed to {contract.new_symbol})" if contract.new_symbol else ""
            notice_service.create(
                uow, now, contract.project_id, entry["agent_id"], "contract_change",
                f"{blast['author']['human']} changed {contract.kind} {contract.target}{rename_note}: "
                f"{contract.before_text or '?'} -> {contract.after_text or '?'}",
                {"contract_id": contract.id, "target": contract.target, "old_symbol": contract.target,
                 "new_symbol": contract.new_symbol, "kind": contract.kind,
                 "before": contract.before_text, "after": contract.after_text,
                 "referencing_files": entry["files"],
                 "author_intent": author_claim.intent if author_claim else None},
            )
        return blast


def mark_status(ctx: ServiceContext, project_id: str, branch: str, status: str) -> list[str]:
    """Advance contracts on a branch: proposed -> committed (push) -> merged (PR merged)."""
    order = {"proposed": 0, "committed": 1, "merged": 2}
    changed: list[str] = []
    with ctx.storage.write() as uow:
        now = ctx.now()
        for contract in uow.contracts.list(project_id, limit=1000, branch=branch):
            if order[contract.status] >= order[status]:
                continue
            contract.status = status
            uow.contracts.update(contract)
            event_service.emit(uow, now, project_id, f"contract.{status}",
                               {"contract_id": contract.id, "branch": branch},
                               agent_id=contract.agent_id, claim_id=contract.claim_id)
            changed.append(contract.id)
    return changed
