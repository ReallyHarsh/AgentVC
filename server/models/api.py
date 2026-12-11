"""Request and response schema for the REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Req(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Sha = Field(default=None, pattern=r"^[0-9a-fA-F]{4,64}$")
Branch = Field(default=None, max_length=255, pattern=r"^[^\s~^:?*\[\\]+$")


class SessionRequest(_Req):
    project: str = Field(min_length=1, max_length=64)
    tool: str = Field(default="custom", min_length=1, max_length=32)
    label: str | None = Field(default=None, max_length=64)


class SessionResponse(BaseModel):
    agent_id: str
    project: str
    human: str
    tool: str
    label: str | None


class PasskeyCreateRequest(_Req):
    project: str = Field(min_length=1, max_length=64)
    tool: str | None = Field(default="custom", max_length=32)
    label: str | None = Field(default=None, max_length=64)
    ttl_seconds: int = Field(default=600, ge=60, le=3600)


class PasskeyCreateResponse(BaseModel):
    id: str
    passkey: str
    project: str
    human: str
    tool: str | None
    label: str | None
    expires_at: str


class PasskeyPairRequest(_Req):
    passkey: str = Field(min_length=6, max_length=64)
    tool: str | None = Field(default=None, max_length=32)
    label: str | None = Field(default=None, max_length=64)


class PasskeyPairResponse(BaseModel):
    token: str
    agent_id: str
    project: str
    human: str
    tool: str
    label: str | None
    passkey_id: str


class ClaimContextPayload(_Req):
    working_summary: str = Field(default="", max_length=4000)
    symbols: list[str] = Field(default_factory=list, max_length=100)
    assumptions: str = Field(default="", max_length=2000)
    progress: Literal["exploring", "editing", "testing", "ready_to_release"] | None = None


class ClaimRequest(_Req):
    paths: list[str] = Field(min_length=1, max_length=500)
    intent: str = Field(min_length=1, max_length=2000)
    task: str = Field(default="", max_length=2000)
    mode: Literal["exclusive", "shared"] = "exclusive"
    branch: str | None = Branch
    base_sha: str | None = Sha
    lease_seconds: int | None = Field(default=None, ge=30, le=7 * 24 * 3600)
    context: ClaimContextPayload | None = None


class ClaimResult(BaseModel):
    status: Literal["granted", "granted_with_warnings", "contested", "needs_approval"]
    claim_id: str | None
    conflicts: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    suggestion: str | None = None
    attempt_id: str | None = None
    lease_expires_at: str | None = None
    paths: list[dict[str, str]] | None = None
    protected_paths: list[str] | None = None
    context: dict[str, Any] | None = None
    unread_notices: list[dict[str, Any]] = []
    priority_directives: list[dict[str, Any]] = []


class CheckRequest(_Req):
    paths: list[str] = Field(min_length=1, max_length=500)


class CheckResult(BaseModel):
    allowed: bool
    held_by: list[dict[str, Any]]
    protected: list[str]
    paused: bool = False
    unread_notices: list[dict[str, Any]] = []
    priority_directives: list[dict[str, Any]] = []


class ReleaseRequest(_Req):
    summary: str = Field(default="", max_length=4000)
    context: ClaimContextPayload | None = None


class ContextUpdateRequest(ClaimContextPayload):
    pass


class ContractRequest(_Req):
    old_symbol: str | None = Field(default=None, min_length=1, max_length=500,
                                   description="Existing (pre-change) symbol or repo path")
    target: str | None = Field(default=None, min_length=1, max_length=500,
                               description="Alias for old_symbol (symbol or repo path)")
    symbol_or_path: str | None = Field(default=None, min_length=1, max_length=500,
                                       description="Alias for old_symbol")
    new_symbol: str | None = Field(default=None, max_length=500)
    kind: Literal["signature", "route", "schema", "config", "other"]
    before: str = Field(default="", max_length=4000)
    after: str = Field(default="", max_length=4000)
    claim_id: str | None = Field(default=None, max_length=64)
    branch: str | None = Branch

    @model_validator(mode="after")
    def _require_target(self) -> "ContractRequest":
        resolved = self.old_symbol or self.target or self.symbol_or_path
        if not resolved:
            raise ValueError("old_symbol (or target) is required")
        self.target = resolved
        return self


class PolicySyncRequest(_Req):
    require_claim: bool | None = None
    protected: list[str] | None = Field(default=None, max_length=500)
    max_exclusive_paths: int | None = Field(default=None, ge=1, le=500)
    max_exclusive_files: int | None = Field(default=None, ge=1, le=500)
    disallow_top_level_dir_exclusive: bool | None = None
    lease_seconds: int | None = Field(default=None, ge=30, le=7 * 24 * 3600)


class AdminNoticeRequest(_Req):
    message: str = Field(min_length=1, max_length=2000)
    kind: Literal["info", "warning", "directive", "contract_change", "claim_overlap", "claim_taken_over", "approval"] = "info"
    priority: Literal["normal", "high"] | None = None


class RevokeRequest(_Req):
    reason: str | None = Field(default=None, max_length=500)


class DecisionRequest(_Req):
    text: str = Field(min_length=1, max_length=4000)


class BriefRequest(_Req):
    task: str = Field(default="", max_length=2000)
    paths: list[str] = Field(default_factory=list, max_length=500)


class VerifyRequest(_Req):
    project: str = Field(min_length=1, max_length=64)
    branch: str | None = Branch
    changed_files: list[str] = Field(default_factory=list, max_length=20000)
    ci: bool = False


class VerifyResult(BaseModel):
    ok: bool
    branch: str | None
    claimants: list[dict[str, Any]]
    violations: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    checked: int
    unread_notices: list[dict[str, Any]] = []
    priority_directives: list[dict[str, Any]] = []


class OkResponse(BaseModel):
    ok: bool
    model_config = ConfigDict(extra="allow")
