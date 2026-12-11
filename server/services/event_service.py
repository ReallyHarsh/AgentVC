"""Event log: every state change writes a sequenced, validated event."""

from __future__ import annotations

from typing import Any

from server.models.events import validate_payload
from server.storage.interfaces import Agent, Claim, Contract, Event, UnitOfWork


def emit(uow: UnitOfWork, ts: str, project_id: str, event_type: str, payload: dict[str, Any],
         agent_id: str | None = None, claim_id: str | None = None) -> int:
    clean = validate_payload(event_type, payload)
    return uow.events.append(project_id, event_type, agent_id, claim_id, clean, ts)


def claim_snapshot(claim: Claim, agent: Agent) -> dict[str, Any]:
    return {
        "id": claim.id,
        "agent_id": claim.agent_id,
        "human": agent.human_name,
        "tool": agent.tool,
        "label": agent.label,
        "branch": claim.branch,
        "task": claim.task,
        "intent": claim.intent,
        "status": claim.status,
        "paths": [{"path": p.path, "mode": p.mode} for p in claim.paths],
        "lease_expires_at": claim.lease_expires_at,
        "forced_by": claim.forced_by,
        "approved_by": claim.approved_by,
        "context": claim.context,
    }


def contract_snapshot(contract: Contract) -> dict[str, Any]:
    return {
        "id": contract.id,
        "agent_id": contract.agent_id,
        "claim_id": contract.claim_id,
        "target": contract.target,
        "kind": contract.kind,
        "before": contract.before_text,
        "after": contract.after_text,
        "new_symbol": contract.new_symbol,
        "status": contract.status,
        "branch": contract.branch,
    }


def event_dict(event: Event) -> dict[str, Any]:
    return {
        "seq": event.seq,
        "project_id": event.project_id,
        "type": event.type,
        "agent_id": event.agent_id,
        "claim_id": event.claim_id,
        "payload": event.payload,
        "ts": event.ts,
    }


def events_since(uow: UnitOfWork, project_id: str, since_seq: int, limit: int = 500) -> list[Event]:
    return uow.events.since(project_id, since_seq, limit)
