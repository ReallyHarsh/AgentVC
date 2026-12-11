"""SQLite (WAL) implementation of the repository interfaces."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from server.storage.interfaces import (
    Agent, AgentRepo, AgentToken, AgentTokenRepo, Claim, ClaimPath, ClaimRepo, Contract, ContractRepo, Decision,
    DecisionRepo, Event, EventRepo, Forecast, ForecastRepo, HonestyRecord, HonestyRepo,
    Human, HumanRepo, Notice, NoticeRepo, Passkey, PasskeyRepo, PathPolicy, PolicyRepo, Project, ProjectRepo,
    Storage, UnitOfWork,
)

_BUSY_TIMEOUT_MS = 15000


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _loads(raw: str | None, default: Any = None) -> Any:
    return default if raw is None else json.loads(raw)


class _Base:
    def __init__(self, conn: sqlite3.Connection):
        self.c = conn


class SqliteHumans(_Base, HumanRepo):
    @staticmethod
    def _row(r) -> Human:
        return Human(r["id"], r["name"], r["token_hash"], bool(r["is_admin"]), r["created_at"],
                     r["revoked_at"], r["revoked_by"], r["revoked_reason"])

    def add(self, human: Human) -> None:
        self.c.execute(
            "INSERT INTO humans (id, name, token_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
            (human.id, human.name, human.token_hash, int(human.is_admin), human.created_at),
        )

    def get(self, human_id: str) -> Human | None:
        r = self.c.execute("SELECT * FROM humans WHERE id=?", (human_id,)).fetchone()
        return self._row(r) if r else None

    def get_by_token_hash(self, token_hash: str) -> Human | None:
        r = self.c.execute("SELECT * FROM humans WHERE token_hash=?", (token_hash,)).fetchone()
        return self._row(r) if r else None

    def get_by_name(self, name: str) -> Human | None:
        r = self.c.execute("SELECT * FROM humans WHERE name=?", (name,)).fetchone()
        return self._row(r) if r else None

    def list(self) -> list[Human]:
        return [self._row(r) for r in self.c.execute("SELECT * FROM humans ORDER BY name")]

    def set_token_hash(self, human_id: str, token_hash: str) -> None:
        self.c.execute("UPDATE humans SET token_hash=? WHERE id=?", (token_hash, human_id))

    def set_revoked(self, human_id: str, revoked_at: str | None, revoked_by: str | None,
                    reason: str | None) -> None:
        self.c.execute("UPDATE humans SET revoked_at=?, revoked_by=?, revoked_reason=? WHERE id=?",
                       (revoked_at, revoked_by, reason, human_id))


class SqliteProjects(_Base, ProjectRepo):
    @staticmethod
    def _row(r) -> Project:
        return Project(r["id"], r["name"], r["repo_url"], r["default_branch"] or "main",
                       _loads(r["config_json"], {}), r["created_at"])

    def add(self, project: Project) -> None:
        self.c.execute(
            "INSERT INTO projects (id, name, repo_url, default_branch, config_json, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (project.id, project.name, project.repo_url, project.default_branch,
             _dumps(project.config), project.created_at),
        )

    def update(self, project: Project) -> None:
        self.c.execute(
            "UPDATE projects SET name=?, repo_url=?, default_branch=?, config_json=? WHERE id=?",
            (project.name, project.repo_url, project.default_branch, _dumps(project.config), project.id),
        )

    def get(self, project_id: str) -> Project | None:
        r = self.c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        return self._row(r) if r else None

    def list(self) -> list[Project]:
        return [self._row(r) for r in self.c.execute("SELECT * FROM projects ORDER BY id")]


class SqliteAgents(_Base, AgentRepo):
    _SELECT = ("SELECT a.*, h.name AS human_name, h.revoked_at AS human_revoked_at"
               " FROM agents a JOIN humans h ON h.id = a.human_id")

    @staticmethod
    def _row(r) -> Agent:
        return Agent(r["id"], r["project_id"], r["human_id"], r["tool"], r["label"], r["last_seen"],
                     r["human_name"], r["revoked_at"], r["revoked_by"], r["revoked_reason"],
                     r["human_revoked_at"], r["paused_at"], r["paused_by"], r["paused_reason"])

    def upsert(self, agent: Agent) -> Agent:
        r = self.c.execute(
            self._SELECT + " WHERE a.project_id=? AND a.human_id=? AND a.tool=? AND a.label IS ?",
            (agent.project_id, agent.human_id, agent.tool, agent.label),
        ).fetchone()
        if r:
            return self._row(r)
        self.c.execute(
            "INSERT INTO agents (id, project_id, human_id, tool, label, last_seen) VALUES (?,?,?,?,?,?)",
            (agent.id, agent.project_id, agent.human_id, agent.tool, agent.label, agent.last_seen),
        )
        return self.get(agent.id)  # type: ignore[return-value]

    def get(self, agent_id: str) -> Agent | None:
        r = self.c.execute(self._SELECT + " WHERE a.id=?", (agent_id,)).fetchone()
        return self._row(r) if r else None

    def list(self, project_id: str) -> list[Agent]:
        rows = self.c.execute(self._SELECT + " WHERE a.project_id=? ORDER BY a.last_seen DESC",
                              (project_id,))
        return [self._row(r) for r in rows]

    def touch(self, agent_id: str, ts: str) -> None:
        self.c.execute("UPDATE agents SET last_seen=? WHERE id=?", (ts, agent_id))

    def set_revoked(self, agent_id: str, revoked_at: str | None, revoked_by: str | None,
                    reason: str | None) -> None:
        self.c.execute("UPDATE agents SET revoked_at=?, revoked_by=?, revoked_reason=? WHERE id=?",
                       (revoked_at, revoked_by, reason, agent_id))

    def set_paused(self, agent_id: str, paused_at: str | None, paused_by: str | None,
                   reason: str | None) -> None:
        self.c.execute("UPDATE agents SET paused_at=?, paused_by=?, paused_reason=? WHERE id=?",
                       (paused_at, paused_by, reason, agent_id))

    def list_for_human(self, human_id: str) -> list[Agent]:
        rows = self.c.execute(self._SELECT + " WHERE a.human_id=? ORDER BY a.project_id, a.id", (human_id,))
        return [self._row(r) for r in rows]


class SqliteClaims(_Base, ClaimRepo):
    @staticmethod
    def _row(r) -> Claim:
        return Claim(
            id=r["id"], project_id=r["project_id"], agent_id=r["agent_id"], branch=r["branch"],
            base_sha=r["base_sha"], task=r["task"], intent=r["intent"], status=r["status"],
            lease_expires_at=r["lease_expires_at"], created_at=r["created_at"],
            released_at=r["released_at"], summary=r["summary"], forced_by=r["forced_by"],
            lease_seconds=r["lease_seconds"], approved_by=r["approved_by"],
            context=_loads(r["context_json"], None),
        )

    def _attach_paths(self, claims: list[Claim]) -> list[Claim]:
        if not claims:
            return claims
        by_id = {c.id: c for c in claims}
        marks = ",".join("?" * len(by_id))
        rows = self.c.execute(
            f"SELECT claim_id, path, mode FROM claim_paths WHERE claim_id IN ({marks}) ORDER BY path",
            list(by_id),
        )
        for r in rows:
            by_id[r["claim_id"]].paths.append(ClaimPath(r["path"], r["mode"]))
        return claims

    def add(self, claim: Claim) -> None:
        self.c.execute(
            "INSERT INTO claims (id, project_id, agent_id, branch, base_sha, task, intent, status,"
            " lease_expires_at, created_at, released_at, summary, forced_by, lease_seconds, approved_by, context_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (claim.id, claim.project_id, claim.agent_id, claim.branch, claim.base_sha, claim.task,
             claim.intent, claim.status, claim.lease_expires_at, claim.created_at, claim.released_at,
             claim.summary, claim.forced_by, claim.lease_seconds, claim.approved_by,
             _dumps(claim.context) if claim.context is not None else None),
        )
        self.set_paths(claim.id, claim.paths)

    def get(self, claim_id: str) -> Claim | None:
        r = self.c.execute("SELECT * FROM claims WHERE id=?", (claim_id,)).fetchone()
        return self._attach_paths([self._row(r)])[0] if r else None

    def list(self, project_id, statuses=None, agent_id=None, branch=None) -> list[Claim]:
        sql = "SELECT * FROM claims WHERE project_id=?"
        args: list[Any] = [project_id]
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            args += list(statuses)
        if agent_id is not None:
            sql += " AND agent_id=?"
            args.append(agent_id)
        if branch is not None:
            sql += " AND branch=?"
            args.append(branch)
        sql += " ORDER BY created_at DESC, id"
        return self._attach_paths([self._row(r) for r in self.c.execute(sql, args)])

    def update(self, claim: Claim) -> None:
        self.c.execute(
            "UPDATE claims SET branch=?, base_sha=?, task=?, intent=?, status=?, lease_expires_at=?,"
            " released_at=?, summary=?, forced_by=?, lease_seconds=?, approved_by=?, context_json=? WHERE id=?",
            (claim.branch, claim.base_sha, claim.task, claim.intent, claim.status,
             claim.lease_expires_at, claim.released_at, claim.summary, claim.forced_by,
             claim.lease_seconds, claim.approved_by,
             _dumps(claim.context) if claim.context is not None else None, claim.id),
        )

    def set_paths(self, claim_id: str, paths: Iterable[ClaimPath]) -> None:
        self.c.execute("DELETE FROM claim_paths WHERE claim_id=?", (claim_id,))
        self.c.executemany(
            "INSERT INTO claim_paths (claim_id, path, mode) VALUES (?,?,?)",
            [(claim_id, p.path, p.mode) for p in paths],
        )

    def expired_active(self, project_id: str, now: str) -> list[Claim]:
        rows = self.c.execute(
            "SELECT * FROM claims WHERE project_id=? AND status='active' AND lease_expires_at < ?",
            (project_id, now),
        )
        return self._attach_paths([self._row(r) for r in rows])


class SqliteContracts(_Base, ContractRepo):
    @staticmethod
    def _row(r) -> Contract:
        return Contract(r["id"], r["project_id"], r["claim_id"], r["agent_id"], r["target"], r["kind"],
                        r["before_text"], r["after_text"], r["status"], _loads(r["blast_json"]),
                        r["created_at"], r["branch"], r["new_symbol"])

    def add(self, contract: Contract) -> None:
        self.c.execute(
            "INSERT INTO contracts (id, project_id, claim_id, agent_id, target, kind, before_text,"
            " after_text, status, blast_json, created_at, branch, new_symbol) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (contract.id, contract.project_id, contract.claim_id, contract.agent_id, contract.target,
             contract.kind, contract.before_text, contract.after_text, contract.status,
             None if contract.blast is None else _dumps(contract.blast), contract.created_at,
             contract.branch, contract.new_symbol),
        )

    def get(self, contract_id: str) -> Contract | None:
        r = self.c.execute("SELECT * FROM contracts WHERE id=?", (contract_id,)).fetchone()
        return self._row(r) if r else None

    def list(self, project_id: str, limit: int = 50, branch: str | None = None) -> list[Contract]:
        sql, args = "SELECT * FROM contracts WHERE project_id=?", [project_id]
        if branch is not None:
            sql += " AND branch=?"
            args.append(branch)
        sql += " ORDER BY created_at DESC, id LIMIT ?"
        args.append(limit)
        return [self._row(r) for r in self.c.execute(sql, args)]

    def update(self, contract: Contract) -> None:
        self.c.execute(
            "UPDATE contracts SET status=?, blast_json=?, branch=? WHERE id=?",
            (contract.status, None if contract.blast is None else _dumps(contract.blast),
             contract.branch, contract.id),
        )


class SqliteNotices(_Base, NoticeRepo):
    @staticmethod
    def _row(r) -> Notice:
        return Notice(r["id"], r["project_id"], r["to_agent"], r["kind"], _loads(r["payload_json"], {}),
                      r["created_at"], r["read_at"])

    def add(self, notice: Notice) -> None:
        self.c.execute(
            "INSERT INTO notices (id, project_id, to_agent, kind, payload_json, created_at, read_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (notice.id, notice.project_id, notice.to_agent, notice.kind, _dumps(notice.payload),
             notice.created_at, notice.read_at),
        )

    def unread(self, agent_id: str) -> list[Notice]:
        rows = self.c.execute(
            "SELECT * FROM notices WHERE to_agent=? AND read_at IS NULL ORDER BY created_at, id",
            (agent_id,),
        )
        return [self._row(r) for r in rows]

    def mark_read(self, notice_ids: Sequence[str], ts: str) -> None:
        self.c.executemany("UPDATE notices SET read_at=? WHERE id=? AND read_at IS NULL",
                           [(ts, nid) for nid in notice_ids])

    def recent(self, project_id: str, limit: int = 50) -> list[Notice]:
        rows = self.c.execute(
            "SELECT * FROM notices WHERE project_id=? ORDER BY created_at DESC, id LIMIT ?",
            (project_id, limit),
        )
        return [self._row(r) for r in rows]


class SqliteDecisions(_Base, DecisionRepo):
    def add(self, decision: Decision) -> None:
        self.c.execute(
            "INSERT INTO decisions (id, project_id, agent_id, human_id, text, created_at) VALUES (?,?,?,?,?,?)",
            (decision.id, decision.project_id, decision.agent_id, decision.human_id, decision.text,
             decision.created_at),
        )

    def recent(self, project_id: str, limit: int = 20) -> list[Decision]:
        rows = self.c.execute(
            "SELECT * FROM decisions WHERE project_id=? ORDER BY created_at DESC, id LIMIT ?",
            (project_id, limit),
        )
        return [Decision(r["id"], r["project_id"], r["agent_id"], r["human_id"], r["text"],
                         r["created_at"]) for r in rows]


class SqlitePolicies(_Base, PolicyRepo):
    def list(self, project_id: str) -> list[PathPolicy]:
        rows = self.c.execute("SELECT * FROM path_policies WHERE project_id=? ORDER BY pattern",
                              (project_id,))
        return [PathPolicy(r["project_id"], r["pattern"], r["policy"]) for r in rows]

    def replace(self, project_id: str, policies: Iterable[PathPolicy]) -> None:
        self.c.execute("DELETE FROM path_policies WHERE project_id=?", (project_id,))
        self.c.executemany(
            "INSERT INTO path_policies (project_id, pattern, policy) VALUES (?,?,?)",
            [(project_id, p.pattern, p.policy) for p in policies],
        )


class SqliteHonesty(_Base, HonestyRepo):
    @staticmethod
    def _row(r) -> HonestyRecord:
        return HonestyRecord(r["claim_id"], r["agent_id"], _loads(r["claimed_json"], []),
                             _loads(r["touched_json"], []), _loads(r["undeclared_json"], []),
                             r["precision"], r["computed_at"])

    def upsert(self, record: HonestyRecord) -> None:
        self.c.execute(
            "INSERT INTO honesty (claim_id, agent_id, claimed_json, touched_json, undeclared_json,"
            " precision, computed_at) VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(claim_id) DO UPDATE SET claimed_json=excluded.claimed_json,"
            " touched_json=excluded.touched_json, undeclared_json=excluded.undeclared_json,"
            " precision=excluded.precision, computed_at=excluded.computed_at",
            (record.claim_id, record.agent_id, _dumps(record.claimed), _dumps(record.touched),
             _dumps(record.undeclared), record.precision, record.computed_at),
        )

    def get(self, claim_id: str) -> HonestyRecord | None:
        r = self.c.execute("SELECT * FROM honesty WHERE claim_id=?", (claim_id,)).fetchone()
        return self._row(r) if r else None

    def for_agent(self, agent_id: str, limit: int = 10) -> list[HonestyRecord]:
        rows = self.c.execute(
            "SELECT * FROM honesty WHERE agent_id=? ORDER BY computed_at DESC LIMIT ?", (agent_id, limit))
        return [self._row(r) for r in rows]


class SqliteForecasts(_Base, ForecastRepo):
    @staticmethod
    def _row(r) -> Forecast:
        return Forecast(r["project_id"], r["branch_a"], r["branch_b"], r["result"],
                        _loads(r["files_json"], []), r["computed_at"])

    def upsert(self, forecast: Forecast) -> None:
        self.c.execute(
            "INSERT INTO forecasts (project_id, branch_a, branch_b, result, files_json, computed_at)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(project_id, branch_a, branch_b) DO UPDATE SET"
            " result=excluded.result, files_json=excluded.files_json, computed_at=excluded.computed_at",
            (forecast.project_id, forecast.branch_a, forecast.branch_b, forecast.result,
             _dumps(forecast.files), forecast.computed_at),
        )

    def get(self, project_id: str, branch_a: str, branch_b: str) -> Forecast | None:
        r = self.c.execute(
            "SELECT * FROM forecasts WHERE project_id=? AND branch_a=? AND branch_b=?",
            (project_id, branch_a, branch_b),
        ).fetchone()
        return self._row(r) if r else None

    def list(self, project_id: str) -> list[Forecast]:
        rows = self.c.execute("SELECT * FROM forecasts WHERE project_id=? ORDER BY branch_a, branch_b",
                              (project_id,))
        return [self._row(r) for r in rows]


class SqliteEvents(_Base, EventRepo):
    @staticmethod
    def _row(r) -> Event:
        return Event(r["seq"], r["project_id"], r["type"], r["agent_id"], r["claim_id"],
                     _loads(r["payload_json"], {}), r["ts"])

    def append(self, project_id, type, agent_id, claim_id, payload, ts) -> int:
        cur = self.c.execute(
            "INSERT INTO events (project_id, type, agent_id, claim_id, payload_json, ts) VALUES (?,?,?,?,?,?)",
            (project_id, type, agent_id, claim_id, _dumps(payload), ts),
        )
        return int(cur.lastrowid)

    def since(self, project_id: str, since_seq: int, limit: int = 500) -> list[Event]:
        rows = self.c.execute(
            "SELECT * FROM events WHERE project_id=? AND seq > ? ORDER BY seq LIMIT ?",
            (project_id, since_seq, limit),
        )
        return [self._row(r) for r in rows]

    def recent(self, project_id: str, limit: int = 50) -> list[Event]:
        rows = self.c.execute(
            "SELECT * FROM events WHERE project_id=? ORDER BY seq DESC LIMIT ?", (project_id, limit))
        return list(reversed([self._row(r) for r in rows]))

    def by_type(self, project_id: str, type: str, limit: int = 500) -> list[Event]:
        rows = self.c.execute(
            "SELECT * FROM events WHERE project_id=? AND type=? ORDER BY seq DESC LIMIT ?",
            (project_id, type, limit),
        )
        return [self._row(r) for r in rows]


class SqlitePasskeys(_Base, PasskeyRepo):
    @staticmethod
    def _row(r) -> Passkey:
        return Passkey(
            r["id"], r["code_hash"], r["human_id"], r["project_id"], r["tool"], r["label"],
            r["expires_at"], r["created_at"], r["used_at"], r["used_by_agent_id"],
        )

    def add(self, passkey: Passkey) -> None:
        self.c.execute(
            "INSERT INTO passkeys (id, code_hash, human_id, project_id, tool, label, expires_at, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (passkey.id, passkey.code_hash, passkey.human_id, passkey.project_id,
             passkey.tool, passkey.label, passkey.expires_at, passkey.created_at),
        )

    def get_by_code_hash(self, code_hash: str) -> Passkey | None:
        r = self.c.execute("SELECT * FROM passkeys WHERE code_hash=?", (code_hash,)).fetchone()
        return self._row(r) if r else None

    def consume(self, passkey_id: str, used_at: str, agent_id: str) -> bool:
        cur = self.c.execute(
            "UPDATE passkeys SET used_at=?, used_by_agent_id=? WHERE id=? AND used_at IS NULL",
            (used_at, agent_id, passkey_id),
        )
        return cur.rowcount == 1


class SqliteAgentTokens(_Base, AgentTokenRepo):
    @staticmethod
    def _row(r) -> AgentToken:
        return AgentToken(
            r["token_hash"], r["agent_id"], r["human_id"], r["project_id"],
            r["created_at"], r["revoked_at"],
        )

    def add(self, token: AgentToken) -> None:
        self.c.execute(
            "INSERT INTO agent_tokens (token_hash, agent_id, human_id, project_id, created_at, revoked_at)"
            " VALUES (?,?,?,?,?,?)",
            (token.token_hash, token.agent_id, token.human_id, token.project_id,
             token.created_at, token.revoked_at),
        )

    def get(self, token_hash: str) -> AgentToken | None:
        r = self.c.execute("SELECT * FROM agent_tokens WHERE token_hash=?", (token_hash,)).fetchone()
        return self._row(r) if r else None

    def revoke_for_agent(self, agent_id: str, revoked_at: str) -> None:
        self.c.execute("UPDATE agent_tokens SET revoked_at=? WHERE agent_id=? AND revoked_at IS NULL",
                       (revoked_at, agent_id))


class SqliteUnitOfWork(UnitOfWork):
    def __init__(self, conn: sqlite3.Connection):
        self.humans = SqliteHumans(conn)
        self.projects = SqliteProjects(conn)
        self.agents = SqliteAgents(conn)
        self.passkeys = SqlitePasskeys(conn)
        self.agent_tokens = SqliteAgentTokens(conn)
        self.claims = SqliteClaims(conn)
        self.contracts = SqliteContracts(conn)
        self.notices = SqliteNotices(conn)
        self.decisions = SqliteDecisions(conn)
        self.policies = SqlitePolicies(conn)
        self.honesty = SqliteHonesty(conn)
        self.forecasts = SqliteForecasts(conn)
        self.events = SqliteEvents(conn)


class SqliteStorage(Storage):
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def migrate(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            scripts = sorted(
                (f for f in resources.files("server.storage.migrations").iterdir()
                 if f.name.endswith(".sql")),
                key=lambda f: f.name,
            )
            for script in scripts:
                number = int(script.name.split("_", 1)[0])
                if number <= version:
                    continue
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for statement in script.read_text(encoding="utf-8").split(";"):
                        if statement.strip():
                            conn.execute(statement)
                    conn.execute(f"PRAGMA user_version={number}")
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[UnitOfWork]:
        conn = self._connect()
        try:
            # IMMEDIATE takes the write lock up front: check-and-claim is serialized.
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield SqliteUnitOfWork(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def reset_runtime_state(self) -> dict[str, int]:
        """Clear all runtime/demo tables in FK-safe order while preserving humans, projects, and policies."""
        tables = (
            "events",
            "forecasts",
            "honesty",
            "decisions",
            "notices",
            "contracts",
            "claim_paths",
            "claims",
            "passkeys",
            "agent_tokens",
            "agents",
        )
        deleted: dict[str, int] = {}
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for table in tables:
                    cur = conn.execute(f"DELETE FROM {table}")
                    deleted[table] = cur.rowcount if cur.rowcount >= 0 else 0
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        return deleted

    @contextmanager
    def read(self) -> Iterator[UnitOfWork]:
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            try:
                yield SqliteUnitOfWork(conn)
            finally:
                conn.execute("ROLLBACK")
        finally:
            conn.close()
