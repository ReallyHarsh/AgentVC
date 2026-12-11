"""Tests for single-use passkey pairing and scoped agent tokens."""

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


def test_passkey_create_and_pair_once(api, world):
    admin = headers(world, "root", admin=True)

    # Unauthenticated passkey creation is rejected.
    assert api.post("/agents/passkey", json={"project": "demo"}).status_code == 401

    created = api.post(
        "/agents/passkey",
        json={"project": "demo", "tool": "antigravity", "label": "feat-passkey", "ttl_seconds": 600},
        headers=admin,
    )
    assert created.status_code == 200
    body = created.json()
    passkey = body["passkey"]
    assert passkey.startswith("AVCS-") and len(passkey) == 19

    # Redeem in lowercase with spaces/hyphens stripped to verify normalization.
    loose = passkey.lower().replace("-", " ")
    paired = api.post("/agents/pair", json={"passkey": loose})
    assert paired.status_code == 200
    p = paired.json()
    assert p["token"].startswith("avcs_pk_")
    assert p["project"] == "demo"
    assert p["human"] == "root"
    assert p["tool"] == "antigravity"
    assert p["label"] == "feat-passkey"

    # Reusing the same passkey is rejected.
    reuse = api.post("/agents/pair", json={"passkey": passkey})
    assert reuse.status_code == 401

    # Scoped token works for ledger and claims on its own project/agent.
    scoped = {"Authorization": f"Bearer {p['token']}", "X-Agent-Id": p["agent_id"]}
    ledger = api.get("/ledger", headers=scoped)
    assert ledger.status_code == 200 and ledger.json()["project"] == "demo"

    claim = api.post("/claims", json={
        "paths": ["src/passkey_demo.py"], "intent": "paired claim", "branch": "feat-passkey",
    }, headers=scoped)
    assert claim.status_code == 200 and claim.json()["status"] == "granted"

    # Least privilege: even though 'root' is an admin, the paired agent token is NOT admin.
    assert api.post("/admin/sync", headers=scoped).status_code == 403
    assert api.put("/projects/demo/policies", json={"require_claim": True}, headers=scoped).status_code == 403

    # Revoking the agent immediately invalidates its paired token.
    rev = api.post(f"/agents/{p['agent_id']}/revoke", json={"reason": "test"}, headers=admin)
    assert rev.status_code == 200
    assert api.get("/ledger", headers=scoped).status_code == 401


def test_passkey_expiry(api, world):
    member = headers(world, "asha")
    created = api.post(
        "/agents/passkey",
        json={"project": "demo", "tool": "codex", "ttl_seconds": 60},
        headers=member,
    )
    assert created.status_code == 200
    passkey = created.json()["passkey"]

    # Advance fake clock past TTL.
    world.clock.advance(61)
    assert api.post("/agents/pair", json={"passkey": passkey}).status_code == 401
