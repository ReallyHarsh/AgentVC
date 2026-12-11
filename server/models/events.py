"""Pydantic payload schema for every event type."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PathModeP(_Payload):
    path: str
    mode: str


class ClaimSnapshot(_Payload):
    id: str
    agent_id: str
    human: str
    tool: str
    label: str | None = None
    branch: str | None = None
    task: str | None = None
    intent: str
    status: str
    paths: list[PathModeP]
    lease_expires_at: str
    forced_by: str | None = None
    approved_by: str | None = None
    context: dict[str, Any] | None = None


class ContractSnapshot(_Payload):
    id: str
    agent_id: str
    claim_id: str | None = None
    target: str
    kind: str
    before: str | None = None
    after: str | None = None
    new_symbol: str | None = None
    status: str
    branch: str | None = None


class AgentSessionP(_Payload):
    agent_id: str
    human: str
    tool: str
    label: str | None = None


class AgentRevokedP(_Payload):
    agent_id: str
    human: str
    tool: str
    label: str | None = None
    by: str
    reason: str | None = None
    released_claims: list[str] = []


class AgentRestoredP(_Payload):
    agent_id: str
    human: str
    tool: str
    label: str | None = None
    by: str


class AgentPausedP(_Payload):
    agent_id: str
    human: str
    tool: str
    label: str | None = None
    by: str
    reason: str | None = None


class AgentResumedP(_Payload):
    agent_id: str
    human: str
    tool: str
    label: str | None = None
    by: str


class HumanRevokedP(_Payload):
    human: str
    by: str
    reason: str | None = None
    agents: list[str] = []
    released_claims: list[str] = []


class HumanRestoredP(_Payload):
    human: str
    by: str


class ClaimCreatedP(_Payload):
    claim: ClaimSnapshot
    warnings: list[dict[str, Any]] = []


class ClaimRenewedP(_Payload):
    claim_id: str
    lease_expires_at: str
    claim: ClaimSnapshot | None = None


class ClaimContestedP(_Payload):
    attempt_id: str
    claim_id: str | None = None
    agent_id: str
    human: str
    tool: str
    paths: list[PathModeP]
    intent: str
    task: str | None = None
    branch: str | None = None
    base_sha: str | None = None
    conflicts: list[dict[str, Any]]


class ClaimIdP(_Payload):
    claim_id: str


class ClaimContextUpdatedP(_Payload):
    claim_id: str
    context: dict[str, Any]
    paths: list[str] = []


class ClaimReleasedP(_Payload):
    claim_id: str
    summary: str | None = None


class ClaimAbandonedP(_Payload):
    claim_id: str
    reason: str
    by: str | None = None


class ClaimForcedP(_Payload):
    claim: ClaimSnapshot
    forced_by: str
    attempt_id: str
    overridden_claims: list[str]


class ClaimApprovalRequestedP(_Payload):
    claim: ClaimSnapshot
    protected_paths: list[str]


class ClaimApprovedP(_Payload):
    claim: ClaimSnapshot
    approved_by: str


class ContractDeclaredP(_Payload):
    contract: ContractSnapshot


class AffectedAgentP(_Payload):
    agent_id: str
    human: str
    tool: str
    files: list[str]


class ContractAffectedP(_Payload):
    contract_id: str
    target: str
    files: list[str]
    agents: list[AffectedAgentP]
    unclaimed_files: list[str]
    ref: str | None = None
    method: str
    error: str | None = None


class ContractStatusP(_Payload):
    contract_id: str
    branch: str | None = None


class NoticeCreatedP(_Payload):
    notice_id: str
    to_agent: str
    kind: str
    summary: str


class NoticeReadP(_Payload):
    notice_ids: list[str]


class VerifyP(_Payload):
    branch: str | None = None
    ci: bool = False
    changed_count: int
    violations: list[dict[str, Any]]
    warnings: list[dict[str, Any]]


class DriftP(_Payload):
    claim_id: str
    agent_id: str
    undeclared: list[str]
    precision: float
    agent_score: float | None = None


class ForecastUpdatedP(_Payload):
    branch_a: str
    branch_b: str
    result: str
    files: list[str]


class DecisionLoggedP(_Payload):
    decision_id: str
    text: str
    human: str | None = None


class WebhookPushP(_Payload):
    branch: str
    after: str | None = None
    deleted: bool = False


class WebhookMergeP(_Payload):
    branch: str
    pr_number: int | None = None


class ContextUpdatedP(_Payload):
    key: str
    updated_by: str
    value: Any = None


EVENT_PAYLOADS: dict[str, type[_Payload]] = {
    "agent.session": AgentSessionP,
    "agent.revoked": AgentRevokedP,
    "agent.restored": AgentRestoredP,
    "agent.paused": AgentPausedP,
    "agent.resumed": AgentResumedP,
    "human.revoked": HumanRevokedP,
    "human.restored": HumanRestoredP,
    "claim.created": ClaimCreatedP,
    "claim.contested": ClaimContestedP,
    "claim.renewed": ClaimRenewedP,
    "claim.context_updated": ClaimContextUpdatedP,
    "claim.stale": ClaimIdP,
    "claim.released": ClaimReleasedP,
    "claim.abandoned": ClaimAbandonedP,
    "claim.forced": ClaimForcedP,
    "claim.approval_requested": ClaimApprovalRequestedP,
    "claim.approved": ClaimApprovedP,
    "contract.declared": ContractDeclaredP,
    "contract.affected": ContractAffectedP,
    "contract.committed": ContractStatusP,
    "contract.merged": ContractStatusP,
    "notice.created": NoticeCreatedP,
    "notice.read": NoticeReadP,
    "verify.passed": VerifyP,
    "verify.failed": VerifyP,
    "drift.detected": DriftP,
    "forecast.updated": ForecastUpdatedP,
    "decision.logged": DecisionLoggedP,
    "webhook.push": WebhookPushP,
    "webhook.merge": WebhookMergeP,
    "context.updated": ContextUpdatedP,
}


def validate_payload(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a payload; unknown event types are rejected."""
    model = EVENT_PAYLOADS.get(event_type)
    if model is None:
        raise ValueError(f"unknown event type: {event_type}")
    return model.model_validate(payload).model_dump(mode="json")
