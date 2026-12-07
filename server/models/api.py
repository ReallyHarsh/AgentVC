"""Request and response schema for the REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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


class ClaimRequest(_Req):
    paths: list[str] = Field(min_length=1, max_length=500)
    intent: str = Field(min_length=1, max_length=2000)
    task: str = Field(default="", max_length=2000)
    mode: Literal["exclusive", "shared"] = "exclusive"
    branch: str | None = Branch
    base_sha: str | None = Sha
    lease_seconds: int | None = Field(default=None, ge=30, le=7 * 24 * 3600)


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


class CheckRequest(_Req):
    paths: list[str] = Field(min_length=1, max_length=500)


class CheckResult(BaseModel):
    allowed: bool
    held_by: list[dict[str, Any]]
    protected: list[str]


class ReleaseRequest(_Req):
    summary: str = Field(default="", max_length=4000)


class ContractRequest(_Req):
    target: str = Field(min_length=1, max_length=500, description="Symbol (dotted) or repo path")
    kind: Literal["signature", "route", "schema", "config", "other"]
    before: str = Field(default="", max_length=4000)
    after: str = Field(default="", max_length=4000)
    claim_id: str | None = Field(default=None, max_length=64)
    branch: str | None = Branch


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


class OkResponse(BaseModel):
    ok: bool
    model_config = ConfigDict(extra="allow")
