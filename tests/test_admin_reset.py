"""Tests for POST /admin/reset runtime state reset."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server.main import create_app


@pytest.fixture
def api(world):
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        yield client


def headers(world, name, admin=False, agent=None):
    world.human(name, admin=admin)
    h = {"Authorization": f"Bearer {world.tokens[name]}"}
    if agent:
        h["X-Agent-Id"] = agent
    return h


def test_admin_reset_requires_admin_and_confirmation(api, world):
    admin = headers(world, "root", admin=True)
    member = headers(world, "asha")

    # Non-admin denied.
    assert api.post("/admin/reset", json={"confirm": "RESET"}, headers=member).status_code == 403
    # Wrong confirmation denied.
    assert api.post("/admin/reset", json={"confirm": "yes"}, headers=admin).status_code == 422


def test_admin_reset_wipes_runtime_state_and_preserves_accounts_and_projects(api, world):
    admin = headers(world, "root", admin=True)

    # Create passkey, pair agent, claim a file, publish context, log decision.
    pk = api.post("/agents/passkey", json={"project": "demo", "tool": "antigravity"}, headers=admin).json()
    paired = api.post("/agents/pair", json={"passkey": pk["passkey"]}).json()
    scoped = {"Authorization": f"Bearer {paired['token']}", "X-Agent-Id": paired["agent_id"]}

    assert api.post("/claims", json={
        "paths": ["src/a.py"], "intent": "demo edit", "branch": "feat-a",
    }, headers=scoped).status_code == 200
    assert api.post("/context", json={"key": "k1", "value": "v1"}, headers=scoped).status_code == 200
    assert api.post("/decisions", json={"text": "use jwt"}, headers=scoped).status_code == 200

    # Reset the whole system.
    res = api.post("/admin/reset", json={"confirm": "RESET"}, headers=admin)
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["deleted"]["claims"] == 1
    assert body["deleted"]["agents"] == 1
    assert body["deleted"]["passkeys"] == 1
    assert body["deleted"]["agent_tokens"] == 1
    assert body["deleted"]["decisions"] == 1
    assert body["deleted"]["context"] == 1
    assert body["preserved"] == ["humans", "projects", "path_policies"]

    # Admin token and project still work; ledger is completely empty.
    ledger = api.get("/ledger?project=demo", headers=admin)
    assert ledger.status_code == 200
    data = ledger.json()
    assert data["claims"] == []
    assert data["decisions"] == []
    assert api.get("/agents?project=demo", headers=admin).json() == []
    # Old paired agent token is invalidated.
    assert api.get("/ledger", headers=scoped).status_code == 401
