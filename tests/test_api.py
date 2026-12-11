"""REST API: authentication, claims flow, events, OpenAPI, errors."""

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


def session(api, world, name, tool="custom", label=None):
    r = api.post("/agents/session", json={"project": world.project, "tool": tool, "label": label},
                 headers=headers(world, name))
    assert r.status_code == 200, r.text
    return headers(world, name, agent=r.json()["agent_id"])


def test_healthz_is_public(api):
    assert api.get("/healthz").json()["ok"] is True


@pytest.mark.parametrize("method, path", [
    ("get", "/ledger?project=demo"), ("post", "/claims"), ("post", "/claims/check"),
    ("get", "/inbox"), ("get", "/events?project=demo"), ("get", "/agents?project=demo"),
    ("get", "/forecast?project=demo"), ("post", "/verify"), ("post", "/contracts"),
    ("post", "/decisions"), ("post", "/agents/session"), ("post", "/claims/x/release"),
])
def test_endpoints_require_bearer_token(api, method, path):
    r = getattr(api, method)(path, **({"json": {}} if method == "post" else {}))
    assert r.status_code == 401
    r = getattr(api, method)(path, headers={"Authorization": "Bearer wrong-token"},
                             **({"json": {}} if method == "post" else {}))
    assert r.status_code == 401


def test_session_is_idempotent_and_tool_is_free_form(api, world):
    h = headers(world, "asha")
    one = api.post("/agents/session", json={"project": "demo", "tool": "codex", "label": "x"}, headers=h).json()
    two = api.post("/agents/session", json={"project": "demo", "tool": "codex", "label": "x"}, headers=h).json()
    assert one["agent_id"] == two["agent_id"]
    bad = api.post("/agents/session", json={"project": "demo", "tool": "Bad Tool!"}, headers=h)
    assert bad.status_code == 422
    missing = api.post("/agents/session", json={"project": "nope", "tool": "x"}, headers=h)
    assert missing.status_code == 404


def test_agent_header_must_belong_to_caller(api, world):
    a = session(api, world, "asha")
    stolen = {"Authorization": headers(world, "ben")["Authorization"], "X-Agent-Id": a["X-Agent-Id"]}
    r = api.post("/claims", json={"paths": ["x.py"], "intent": "i", "branch": "feat-b"}, headers=stolen)
    assert r.status_code == 403
    # Legacy X-AVCS-Agent header remains supported as an alias.
    legacy = {"Authorization": a["Authorization"], "X-AVCS-Agent": a["X-Agent-Id"]}
    assert api.post("/claims/check", json={"paths": ["x.py"]}, headers=legacy).status_code == 200


def test_claim_flow_over_rest(api, world):
    a, b = session(api, world, "asha", "codex"), session(api, world, "ben", "claude_code")
    r = api.post("/claims", json={"paths": ["src/auth.py"], "intent": "JWT auth", "branch": "feat-a"}, headers=a)
    assert r.status_code == 200 and r.json()["status"] == "granted"
    cid = r.json()["claim_id"]
    r = api.post("/claims", json={"paths": ["src/auth.py"], "intent": "other", "branch": "feat-b"}, headers=b).json()
    assert r["status"] == "contested" and r["claim_id"]
    assert r["conflicts"][0]["held_by"]["human"] == "asha"
    assert r["conflicts"][0]["held_by"]["tool"] == "codex"
    assert r["conflicts"][0]["intent"] == "JWT auth"
    chk = api.post("/claims/check", json={"paths": ["src/auth.py"]}, headers=b).json()
    assert chk["allowed"] is False
    assert api.post(f"/claims/{cid}/heartbeat", headers=a).json()["ok"] is True
    assert api.post(f"/claims/{cid}/release", json={"summary": "done"}, headers=b).status_code == 403
    assert api.post(f"/claims/{cid}/release", json={"summary": "done"}, headers=a).json()["status"] == "done"
    ledger = api.get("/ledger", headers=a).json()
    assert ledger["claims"] == [] and ledger["protected"]
    events = api.get("/events?project=demo&since=0", headers=a).json()
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs)
    assert {"agent.session", "claim.created", "claim.contested", "claim.released"} <= {e["type"] for e in events}
    later = api.get(f"/events?project=demo&since={seqs[2]}", headers=a).json()
    assert [e["seq"] for e in later] == seqs[3:]


def test_malformed_paths_and_bodies_rejected(api, world):
    a = session(api, world, "asha")
    for paths in (["../x"], ["/abs"], ["src/*.py"], []):
        r = api.post("/claims", json={"paths": paths, "intent": "i", "branch": "feat-a"}, headers=a)
        assert r.status_code == 422, paths
    r = api.post("/claims", json={"paths": ["a.py"], "intent": "i", "branch": "feat-a", "unknown": 1}, headers=a)
    assert r.status_code == 422
    r = api.post("/claims", json={"paths": ["a.py"], "intent": "i", "branch": "bad branch"}, headers=a)
    assert r.status_code == 422
    r = api.post("/claims", json={"paths": ["a.py"], "intent": "i", "branch": "main"}, headers=a)
    assert r.status_code == 400


def test_admin_endpoints_gated(api, world):
    a, b = session(api, world, "asha"), session(api, world, "ben")
    admin = headers(world, "root", admin=True)
    api.post("/claims", json={"paths": ["x.py"], "intent": "i", "branch": "feat-a"}, headers=a)
    contested = api.post("/claims", json={"paths": ["x.py"], "intent": "j", "branch": "feat-b"}, headers=b).json()
    cid = contested["claim_id"]
    assert api.post(f"/claims/{cid}/force", headers=b).status_code == 403
    assert api.post(f"/claims/{cid}/force", headers=admin).json()["ok"] is True
    pending = api.post("/claims", json={"paths": ["db/schema.sql"], "intent": "migrate", "branch": "feat-a"},
                       headers=a).json()
    assert pending["status"] == "needs_approval"
    assert api.post(f"/claims/{pending['claim_id']}/approve", headers=a).status_code == 403
    assert api.post(f"/claims/{pending['claim_id']}/approve", headers=admin).json()["status"] == "active"


def test_unread_notices_piggybacked_and_policy_sync(api, world):
    a, b = session(api, world, "asha", "codex"), session(api, world, "ben", "claude_code")
    admin = headers(world, "root", admin=True)
    assert api.post("/claims", json={"paths": ["src/shared.py"], "intent": "read", "mode": "shared",
                                     "branch": "feat-a"}, headers=a).status_code == 200
    assert api.post("/claims", json={"paths": ["src/shared.py"], "intent": "edit", "mode": "exclusive",
                                     "branch": "feat-b"}, headers=b).status_code == 200
    chk = api.post("/claims/check", json={"paths": ["src/other.py"]}, headers=a).json()
    assert len(chk["unread_notices"]) == 1 and chk["unread_notices"][0]["kind"] == "claim_overlap"
    clm = api.post("/claims", json={"paths": ["src/mine.py"], "intent": "more", "branch": "feat-a"}, headers=a).json()
    assert len(clm["unread_notices"]) == 1  # still unread until inbox() is called
    assert len(api.get("/inbox", headers=a).json()) == 1
    assert api.post("/claims/check", json={"paths": ["src/other.py"]}, headers=a).json()["unread_notices"] == []

    # PUT /projects/{id}/policies and POST /admin/sync (admin only)
    denied = api.put("/projects/demo/policies", json={
        "require_claim": True, "protected": ["*.lock"], "max_exclusive_paths": 10,
    }, headers=a)
    assert denied.status_code == 403
    pol = api.put("/projects/demo/policies", json={
        "require_claim": True, "protected": ["*.lock"], "max_exclusive_paths": 10,
    }, headers=admin)
    assert pol.status_code == 200 and pol.json()["require_claim"] is True
    assert api.post("/admin/sync", headers=a).status_code == 403
    assert api.post("/admin/sync", headers=admin).json()["ok"] is True


def test_decisions_and_agents(api, world):
    a = session(api, world, "asha", "codex")
    d = api.post("/decisions", json={"text": "Use JWT with RS256"}, headers=a).json()
    assert d["text"] == "Use JWT with RS256"
    ledger = api.get("/ledger", headers=a).json()
    assert ledger["decisions"][0]["text"] == "Use JWT with RS256"
    agents = api.get("/agents?project=demo", headers=a).json()
    assert agents[0]["tool"] == "codex" and agents[0]["honesty_score"] is None


def test_openapi_documents_endpoints(api):
    spec = api.get("/openapi.json").json()
    for path in ["/agents/session", "/ledger", "/claims", "/claims/check", "/claims/{claim_id}/heartbeat",
                 "/claims/{claim_id}/release", "/claims/{claim_id}/force", "/claims/{claim_id}/approve",
                 "/contracts", "/contracts/{contract_id}", "/inbox", "/decisions", "/forecast", "/agents",
                 "/events", "/stream", "/verify", "/webhooks/github", "/healthz",
                 "/projects/{project_id}/policies", "/admin/sync"]:
        assert path in spec["paths"], path
