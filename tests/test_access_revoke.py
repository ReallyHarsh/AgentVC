"""Access revocation: agent sessions and humans, over REST, the dashboard cookie, SSE and avcs-admin."""

from __future__ import annotations

import re
import threading

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from server import sse
from server.main import create_app
from server.manage import app as admin_cli
from server.services import access_service, agent_service, auth_service
from server.services.common import Forbidden, Invalid, Unauthorized


@pytest.fixture
def api(world):
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        yield client


def bearer(world, name, admin=False, agent=None):
    world.human(name, admin=admin)
    h = {"Authorization": f"Bearer {world.tokens[name]}"}
    if agent:
        h["X-Agent-Id"] = agent
    return h


def session(api, world, name, tool="custom", label=None):
    r = api.post("/agents/session", json={"project": world.project, "tool": tool, "label": label},
                 headers=bearer(world, name))
    assert r.status_code == 200, r.text
    return r.json()["agent_id"]


def claim_status(world, claim_id):
    with world.storage.read() as uow:
        return uow.claims.get(claim_id).status


# ---- agent sessions ---------------------------------------------------------------------------

def test_revoked_agent_session_is_refused_and_its_claims_are_freed(api, world):
    root = bearer(world, "root", admin=True)
    agent_id = session(api, world, "asha", "codex", "feat-a")
    a = bearer(world, "asha", agent=agent_id)
    claim_id = api.post("/claims", json={"paths": ["src/auth.py"], "intent": "auth", "branch": "feat-a"},
                        headers=a).json()["claim_id"]

    # members cannot revoke
    member = bearer(world, "ben")
    assert api.post(f"/agents/{agent_id}/revoke", json={}, headers=member).status_code == 403

    r = api.post(f"/agents/{agent_id}/revoke", json={"reason": "leaked session"}, headers=root)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revoked"] is True and body["released_claims"] == [claim_id]
    assert claim_status(world, claim_id) == "abandoned"

    # the existing credentials (token + X-Agent-Id) no longer authorize agent operations
    assert api.post("/claims", json={"paths": ["x.py"], "intent": "i", "branch": "feat-a"}, headers=a).status_code == 403
    assert api.post("/claims/check", json={"paths": ["x.py"]}, headers=a).status_code == 403
    assert api.post("/verify", json={"branch": "feat-a", "files": ["x.py"]}, headers=a).status_code == 403
    # and the same session cannot simply be registered again
    again = api.post("/agents/session", json={"project": world.project, "tool": "codex", "label": "feat-a"},
                     headers=bearer(world, "asha"))
    assert again.status_code == 403 and "revoked" in again.json()["detail"]

    listed = {x["agent_id"]: x for x in api.get(f"/agents?project={world.project}", headers=root).json()}
    assert listed[agent_id]["revoked"] is True and listed[agent_id]["revoked_reason"] == "leaked session"
    assert listed[agent_id]["revoked_by"] == "root"

    events = [e for e in api.get(f"/events?project={world.project}", headers=root).json() if e["type"] == "agent.revoked"]
    assert events and events[-1]["payload"]["released_claims"] == [claim_id]
    assert events[-1]["payload"]["by"] == "root"

    # double revoke is rejected; restore brings the session back
    assert api.post(f"/agents/{agent_id}/revoke", json={}, headers=root).status_code == 422
    assert api.post(f"/agents/{agent_id}/restore", headers=member).status_code == 403
    assert api.post(f"/agents/{agent_id}/restore", headers=root).json()["revoked"] is False
    assert api.post("/claims/check", json={"paths": ["x.py"]}, headers=a).status_code == 200
    assert "agent.restored" in world.event_types()


def test_revoke_unknown_agent_is_404(api, world):
    assert api.post("/agents/a_missing/revoke", json={}, headers=bearer(world, "root", admin=True)).status_code == 404


# ---- humans -----------------------------------------------------------------------------------

def test_revoked_human_token_stops_working_everywhere(api, world):
    root = bearer(world, "root", admin=True)
    agent_id = session(api, world, "cara", "opencode")
    c = bearer(world, "cara", agent=agent_id)
    claim_id = api.post("/claims", json={"paths": ["src/a.py"], "intent": "i", "branch": "feat-c"},
                        headers=c).json()["claim_id"]

    assert api.get("/admin/humans", headers=bearer(world, "ben")).status_code == 403
    assert api.post("/admin/humans/cara/revoke", json={}, headers=bearer(world, "ben")).status_code == 403

    r = api.post("/admin/humans/cara/revoke", json={"reason": "left the team"}, headers=root)
    assert r.status_code == 200, r.text
    assert r.json()["revoked"] is True and r.json()["released_claims"] == [claim_id]
    assert claim_status(world, claim_id) == "abandoned"

    plain = {"Authorization": f"Bearer {world.tokens['cara']}"}
    for call in (lambda: api.get(f"/agents?project={world.project}", headers=plain),
                 lambda: api.get(f"/events?project={world.project}", headers=plain),
                 lambda: api.post("/claims/check", json={"paths": ["x.py"]}, headers=c),
                 lambda: api.post("/agents/session", json={"project": world.project, "tool": "other"}, headers=plain)):
        resp = call()
        assert resp.status_code == 401 and "revoked" in resp.json()["detail"]

    humans = {h["name"]: h for h in api.get("/admin/humans", headers=root).json()}
    assert humans["cara"]["revoked"] and humans["cara"]["revoked_reason"] == "left the team"
    assert humans["cara"]["agents"][0]["agent_id"] == agent_id
    assert "token_hash" not in humans["cara"]
    revoked = [e for e in world.events() if e.type == "human.revoked"]
    assert revoked and revoked[-1].payload["agents"] == [agent_id]
    agents = {x["agent_id"]: x for x in api.get(f"/agents?project={world.project}", headers=root).json()}
    assert agents[agent_id]["revoked"] is True and agents[agent_id]["human_revoked"] is True

    assert api.post("/admin/humans/cara/restore", headers=root).json()["revoked"] is False
    assert api.post("/claims/check", json={"paths": ["x.py"]}, headers=c).status_code == 200
    assert "human.restored" in world.event_types()


def test_admins_cannot_lock_themselves_or_everyone_out(api, world):
    root = bearer(world, "root", admin=True)
    r = api.post("/admin/humans/root/revoke", json={}, headers=root)
    assert r.status_code == 422 and "your own" in r.json()["detail"]
    bearer(world, "second", admin=True)
    # revoking another admin is fine while one active admin remains...
    assert api.post("/admin/humans/second/revoke", json={}, headers=root).status_code == 200
    # ...but the service refuses to revoke the last one (e.g. from the operator CLI)
    with pytest.raises(Invalid):
        access_service.operator_revoke_human(world.ctx, "root")
    assert api.post("/admin/humans/nobody/revoke", json={}, headers=root).status_code == 404


def test_services_enforce_revocation_directly(world):
    agent = world.agent("asha", "codex")
    root = world.human("root", admin=True)
    access_service.revoke_agent(world.ctx, root, agent.agent_id)
    caller = world.human("asha")
    with pytest.raises(Forbidden):
        agent_service.resolve_agent(world.ctx, caller, agent.agent_id)
    with pytest.raises(Forbidden):
        access_service.revoke_agent(world.ctx, caller, agent.agent_id)  # members cannot
    access_service.revoke_human(world.ctx, root, "asha")
    with pytest.raises(Unauthorized):
        auth_service.authenticate(world.ctx, world.tokens["asha"])


# ---- dashboard and live stream ------------------------------------------------------------------

def test_revoked_human_loses_dashboard_cookie_session(world):
    world.human("root", admin=True)
    world.human("dev")
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        assert client.post("/login", json={"token": world.tokens["dev"]}).status_code == 200
        assert client.get("/", follow_redirects=False).status_code == 200
        access_service.operator_revoke_human(world.ctx, "dev")
        assert client.get("/", follow_redirects=False).status_code == 303
        assert client.get(f"/events?project={world.project}").status_code == 401
        assert client.post("/login", json={"token": world.tokens["dev"]}).status_code == 401


def test_open_sse_stream_ends_when_access_is_revoked(world, live, monkeypatch):
    monkeypatch.setattr(sse, "ACCESS_CHECK_SECONDS", 0.5)
    world.human("root", admin=True)
    world.human("watcher")
    seen: list[str] = []
    connected = threading.Event()
    done = threading.Event()

    def read():
        with httpx.Client(timeout=20) as client:
            with client.stream("GET", f"{live.url}/stream?project={world.project}",
                               headers={"Authorization": f"Bearer {world.tokens['watcher']}"}) as resp:
                assert resp.status_code == 200
                connected.set()
                for line in resp.iter_lines():
                    if line.startswith("event: "):
                        seen.append(line[7:])
        done.set()

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    assert connected.wait(10)
    access_service.operator_revoke_human(world.ctx, "watcher")
    assert done.wait(10), "stream stayed open after the human was revoked"
    assert seen[-1] == "access.revoked"
    # reconnecting with the same token is refused
    assert httpx.get(f"{live.url}/stream?project={world.project}",
                     headers={"Authorization": f"Bearer {world.tokens['watcher']}"}, timeout=5).status_code == 401


# ---- admin warnings and the operator CLI ----------------------------------------------------------

def test_admin_can_send_a_warning_notice(api, world):
    agent_id = session(api, world, "asha", "codex")
    root = bearer(world, "root", admin=True)
    r = api.post(f"/agents/{agent_id}/notice", json={"message": "Claim before editing", "kind": "warning"},
                 headers=root)
    assert r.status_code == 200 and r.json()["kind"] == "warning"
    created = [e for e in world.events() if e.type == "notice.created"]
    assert created[-1].payload["kind"] == "warning" and created[-1].payload["to_agent"] == agent_id


def test_operator_cli_revoke_and_restore(tmp_path, monkeypatch):
    from server.config import Settings
    from server.services.common import ServiceContext
    from server.storage.sqlite_repo import SqliteStorage

    path = tmp_path / "ops.db"
    monkeypatch.setenv("AVCS_DB_PATH", str(path))
    monkeypatch.setenv("AVCS_MIRROR_DIR", str(tmp_path / "mirrors"))
    storage = SqliteStorage(path)
    storage.migrate()
    ctx = ServiceContext(storage=storage, settings=Settings.from_env())
    runner = CliRunner()
    runner.invoke(admin_cli, ["add-human", "root", "--admin"], catch_exceptions=False)
    out = runner.invoke(admin_cli, ["add-human", "dev"], catch_exceptions=False).output
    token = re.search(r"(avcs_[A-Za-z0-9_-]+)", out).group(1)

    r = runner.invoke(admin_cli, ["revoke-human", "dev", "--reason", "rotation"], catch_exceptions=False)
    assert r.exit_code == 0 and "Revoked dev" in r.output
    with pytest.raises(Unauthorized):
        auth_service.authenticate(ctx, token)
    assert "revoked" in runner.invoke(admin_cli, ["list-humans"], catch_exceptions=False).output
    assert runner.invoke(admin_cli, ["revoke-human", "dev"]).exit_code == 1  # already revoked
    assert runner.invoke(admin_cli, ["restore-human", "dev"], catch_exceptions=False).exit_code == 0
    assert auth_service.authenticate(ctx, token).human_name == "dev"


def test_migration_upgrades_an_existing_database(tmp_path):
    """A database created before migration 003 keeps its rows and gains the revoke columns."""
    import sqlite3

    from server.storage.sqlite_repo import SqliteStorage

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    from importlib import resources
    for name in ("001_initial.sql", "002_contract_new_symbol.sql"):
        sql = resources.files("server.storage.migrations").joinpath(name).read_text(encoding="utf-8")
        for statement in sql.split(";"):
            if statement.strip():
                conn.execute(statement)
    conn.execute("INSERT INTO humans (id, name, token_hash, is_admin, created_at) VALUES ('h1','old','x',0,'t')")
    conn.execute("PRAGMA user_version=2")
    conn.commit()
    conn.close()

    storage = SqliteStorage(path)
    storage.migrate()
    with storage.read() as uow:
        human = uow.humans.get_by_name("old")
    assert human is not None and human.revoked_at is None
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agents)")}
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    assert {"revoked_at", "revoked_by", "revoked_reason"} <= cols and version >= 3
