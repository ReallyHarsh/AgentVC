"""Repository interfaces. Services depend only on these, never on SQLite directly.

A `Storage` hands out units of work. A write unit of work is one transaction that
serializes against all other writers (the claim engine relies on this).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence


# ---- records -------------------------------------------------------------------------


@dataclass
class Human:
    id: str
    name: str
    token_hash: str
    is_admin: bool
    created_at: str
    revoked_at: str | None = None
    revoked_by: str | None = None
    revoked_reason: str | None = None


@dataclass
class Project:
    id: str
    name: str
    repo_url: str | None
    default_branch: str
    config: dict[str, Any]
    created_at: str


@dataclass
class Agent:
    id: str
    project_id: str
    human_id: str
    tool: str
    label: str | None
    last_seen: str | None
    human_name: str = ""
    revoked_at: str | None = None
    revoked_by: str | None = None
    revoked_reason: str | None = None
    human_revoked_at: str | None = None
    paused_at: str | None = None
    paused_by: str | None = None
    paused_reason: str | None = None


@dataclass
class Passkey:
    id: str
    code_hash: str
    human_id: str
    project_id: str
    tool: str | None
    label: str | None
    expires_at: str
    created_at: str
    used_at: str | None = None
    used_by_agent_id: str | None = None


@dataclass
class AgentToken:
    token_hash: str
    agent_id: str
    human_id: str
    project_id: str
    created_at: str
    revoked_at: str | None = None


@dataclass
class ClaimPath:
    path: str
    mode: str


@dataclass
class Claim:
    id: str
    project_id: str
    agent_id: str
    branch: str | None
    base_sha: str | None
    task: str | None
    intent: str
    status: str
    lease_expires_at: str
    created_at: str
    released_at: str | None = None
    summary: str | None = None
    forced_by: str | None = None
    lease_seconds: int = 1800
    approved_by: str | None = None
    context: dict[str, Any] | None = None
    paths: list[ClaimPath] = field(default_factory=list)


@dataclass
class Contract:
    id: str
    project_id: str
    claim_id: str | None
    agent_id: str
    target: str
    kind: str
    before_text: str | None
    after_text: str | None
    status: str
    blast: dict[str, Any] | None
    created_at: str
    branch: str | None
    new_symbol: str | None = None


@dataclass
class Notice:
    id: str
    project_id: str
    to_agent: str
    kind: str
    payload: dict[str, Any]
    created_at: str
    read_at: str | None


@dataclass
class Decision:
    id: str
    project_id: str
    agent_id: str | None
    human_id: str | None
    text: str
    created_at: str


@dataclass
class PathPolicy:
    project_id: str
    pattern: str
    policy: str


@dataclass
class HonestyRecord:
    claim_id: str
    agent_id: str
    claimed: list[str]
    touched: list[str]
    undeclared: list[str]
    precision: float
    computed_at: str


@dataclass
class Forecast:
    project_id: str
    branch_a: str
    branch_b: str
    result: str
    files: list[str]
    computed_at: str


@dataclass
class Event:
    seq: int
    project_id: str
    type: str
    agent_id: str | None
    claim_id: str | None
    payload: dict[str, Any]
    ts: str


# ---- repositories ---------------------------------------------------------------------


class HumanRepo(ABC):
    @abstractmethod
    def add(self, human: Human) -> None: ...
    @abstractmethod
    def get(self, human_id: str) -> Human | None: ...
    @abstractmethod
    def get_by_token_hash(self, token_hash: str) -> Human | None: ...
    @abstractmethod
    def get_by_name(self, name: str) -> Human | None: ...
    @abstractmethod
    def list(self) -> list[Human]: ...
    @abstractmethod
    def set_token_hash(self, human_id: str, token_hash: str) -> None: ...
    @abstractmethod
    def set_revoked(self, human_id: str, revoked_at: str | None, revoked_by: str | None,
                    reason: str | None) -> None:
        """Revoke (revoked_at set) or restore (all None) a human's access."""


class ProjectRepo(ABC):
    @abstractmethod
    def add(self, project: Project) -> None: ...
    @abstractmethod
    def update(self, project: Project) -> None: ...
    @abstractmethod
    def get(self, project_id: str) -> Project | None: ...
    @abstractmethod
    def list(self) -> list[Project]: ...


class AgentRepo(ABC):
    @abstractmethod
    def upsert(self, agent: Agent) -> Agent:
        """Insert or return the existing agent for (project, human, tool, label)."""
    @abstractmethod
    def get(self, agent_id: str) -> Agent | None: ...
    @abstractmethod
    def list(self, project_id: str) -> list[Agent]: ...
    @abstractmethod
    def touch(self, agent_id: str, ts: str) -> None: ...
    @abstractmethod
    def set_revoked(self, agent_id: str, revoked_at: str | None, revoked_by: str | None,
                    reason: str | None) -> None:
        """Revoke (revoked_at set) or restore (all None) one agent session."""
    @abstractmethod
    def set_paused(self, agent_id: str, paused_at: str | None, paused_by: str | None,
                   reason: str | None) -> None:
        """Pause/freeze (paused_at set) or resume (all None) one agent session."""
    @abstractmethod
    def list_for_human(self, human_id: str) -> list[Agent]: ...


class ClaimRepo(ABC):
    @abstractmethod
    def add(self, claim: Claim) -> None:
        """Insert the claim row and its paths."""
    @abstractmethod
    def get(self, claim_id: str) -> Claim | None: ...
    @abstractmethod
    def list(
        self,
        project_id: str,
        statuses: Sequence[str] | None = None,
        agent_id: str | None = None,
        branch: str | None = None,
    ) -> list[Claim]:
        """Claims with paths, newest first."""
    @abstractmethod
    def update(self, claim: Claim) -> None:
        """Persist scalar fields (status, lease, intent, ...)."""
    @abstractmethod
    def set_paths(self, claim_id: str, paths: Iterable[ClaimPath]) -> None: ...
    @abstractmethod
    def expired_active(self, project_id: str, now: str) -> list[Claim]: ...


class ContractRepo(ABC):
    @abstractmethod
    def add(self, contract: Contract) -> None: ...
    @abstractmethod
    def get(self, contract_id: str) -> Contract | None: ...
    @abstractmethod
    def list(self, project_id: str, limit: int = 50, branch: str | None = None) -> list[Contract]: ...
    @abstractmethod
    def update(self, contract: Contract) -> None: ...


class NoticeRepo(ABC):
    @abstractmethod
    def add(self, notice: Notice) -> None: ...
    @abstractmethod
    def unread(self, agent_id: str) -> list[Notice]: ...
    @abstractmethod
    def mark_read(self, notice_ids: Sequence[str], ts: str) -> None: ...
    @abstractmethod
    def recent(self, project_id: str, limit: int = 50) -> list[Notice]: ...


class DecisionRepo(ABC):
    @abstractmethod
    def add(self, decision: Decision) -> None: ...
    @abstractmethod
    def recent(self, project_id: str, limit: int = 20) -> list[Decision]: ...


class PolicyRepo(ABC):
    @abstractmethod
    def list(self, project_id: str) -> list[PathPolicy]: ...
    @abstractmethod
    def replace(self, project_id: str, policies: Iterable[PathPolicy]) -> None: ...


class HonestyRepo(ABC):
    @abstractmethod
    def upsert(self, record: HonestyRecord) -> None: ...
    @abstractmethod
    def get(self, claim_id: str) -> HonestyRecord | None: ...
    @abstractmethod
    def for_agent(self, agent_id: str, limit: int = 10) -> list[HonestyRecord]: ...


class ForecastRepo(ABC):
    @abstractmethod
    def upsert(self, forecast: Forecast) -> None: ...
    @abstractmethod
    def get(self, project_id: str, branch_a: str, branch_b: str) -> Forecast | None: ...
    @abstractmethod
    def list(self, project_id: str) -> list[Forecast]: ...


class EventRepo(ABC):
    @abstractmethod
    def append(self, project_id: str, type: str, agent_id: str | None, claim_id: str | None,
               payload: dict[str, Any], ts: str) -> int:
        """Append an event and return its sequence number."""
    @abstractmethod
    def since(self, project_id: str, since_seq: int, limit: int = 500) -> list[Event]: ...
    @abstractmethod
    def recent(self, project_id: str, limit: int = 50) -> list[Event]: ...
    @abstractmethod
    def by_type(self, project_id: str, type: str, limit: int = 500) -> list[Event]: ...


class PasskeyRepo(ABC):
    @abstractmethod
    def add(self, passkey: Passkey) -> None: ...
    @abstractmethod
    def get_by_code_hash(self, code_hash: str) -> Passkey | None: ...
    @abstractmethod
    def consume(self, passkey_id: str, used_at: str, agent_id: str) -> bool:
        """Atomically mark a passkey used; returns False if already used."""


class AgentTokenRepo(ABC):
    @abstractmethod
    def add(self, token: AgentToken) -> None: ...
    @abstractmethod
    def get(self, token_hash: str) -> AgentToken | None: ...
    @abstractmethod
    def revoke_for_agent(self, agent_id: str, revoked_at: str) -> None: ...


class UnitOfWork(ABC):
    humans: HumanRepo
    projects: ProjectRepo
    agents: AgentRepo
    passkeys: PasskeyRepo
    agent_tokens: AgentTokenRepo
    claims: ClaimRepo
    contracts: ContractRepo
    notices: NoticeRepo
    decisions: DecisionRepo
    policies: PolicyRepo
    honesty: HonestyRepo
    forecasts: ForecastRepo
    events: EventRepo


class Storage(ABC):
    @abstractmethod
    def migrate(self) -> None: ...

    @abstractmethod
    def write(self) -> AbstractContextManager[UnitOfWork]:
        """A serialized read-write transaction; commits on success, rolls back on error."""

    @abstractmethod
    def read(self) -> AbstractContextManager[UnitOfWork]:
        """A read-only snapshot."""
