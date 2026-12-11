"""Shared service plumbing: context, clock, ids and domain errors."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol

from server.config import Settings
from server.storage.interfaces import Storage

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_ts(dt: datetime) -> str:
    """Fixed-width UTC ISO-8601, so timestamps compare correctly as strings."""
    return dt.astimezone(timezone.utc).strftime(_TS_FORMAT)


def from_ts(ts: str) -> datetime:
    return datetime.strptime(ts, _TS_FORMAT).replace(tzinfo=timezone.utc)


def add_seconds(ts: str, seconds: float) -> str:
    return to_ts(from_ts(ts) + timedelta(seconds=seconds))


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


class AnalysisHook(Protocol):
    """Implemented by the analysis worker; services only enqueue work."""

    def enqueue(self, job: str, **kwargs: Any) -> None: ...


class _NoAnalysis:
    def enqueue(self, job: str, **kwargs: Any) -> None:
        return None


@dataclass
class ServiceContext:
    storage: Storage
    settings: Settings = field(default_factory=Settings)
    clock: Callable[[], datetime] = utc_now
    analysis: AnalysisHook = field(default_factory=_NoAnalysis)

    def now(self) -> str:
        return to_ts(self.clock())


@dataclass
class Caller:
    """The authenticated identity of a request: a human, optionally acting as an agent."""

    human_id: str
    human_name: str
    is_admin: bool
    agent_id: str | None = None
    project_id: str | None = None
    tool: str | None = None
    label: str | None = None
    paused: bool = False


class ServiceError(Exception):
    status_code = 400

    def __init__(self, message: str, **details: Any):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(ServiceError):
    status_code = 404


class Forbidden(ServiceError):
    status_code = 403


class Unauthorized(ServiceError):
    status_code = 401


class Conflict(ServiceError):
    status_code = 409


class Invalid(ServiceError):
    status_code = 422


class BadRequest(ServiceError):
    status_code = 400
