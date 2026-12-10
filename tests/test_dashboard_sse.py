"""Dashboard pages and the SSE stream (live updates and Last-Event-ID resume)."""

from __future__ import annotations

import json
import threading

import httpx
from fastapi.testclient import TestClient

from server.main import create_app
from server.services import claim_service
from server.services.claim_service import ClaimInput


def _read_events(url, headers, want, timeout=15.0, connected: threading.Event | None = None):
    """Read SSE events until `want` events arrive."""
    got = []
    with httpx.Client(timeout=timeout) as client:
        with client.stream("GET", url, headers=headers) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            if connected is not None:
                connected.set()
            event = {}
            for line in resp.iter_lines():
                if line.startswith("id: "):
                    event["id"] = int(line[4:])
                elif line.startswith("event: "):
                    event["type"] = line[7:]
                elif line.startswith("data: "):
                    event["data"] = json.loads(line[6:])
                elif line == "" and "id" in event:
                    got.append(event)
                    event = {}
                    if len(got) >= want:
                        return got
    return got


def test_stream_delivers_new_events_and_resumes_from_last_event_id(world, live):
    a, b = world.agent("asha"), world.agent("ben")
    auth = {"Authorization": f"Bearer {world.tokens['asha']}"}
    start = world.events()[-1].seq
    results = {}
    connected = threading.Event()

    def reader():
        results["live"] = _read_events(f"{live.url}/stream?project={world.project}", auth, want=2,
                                       connected=connected)

    t = threading.Thread(target=reader)
    t.start()
    assert connected.wait(timeout=10), "SSE stream did not connect in time"
    claim_service.claim(world.ctx, a, ClaimInput(paths=["x.py"], intent="i", branch="b1"))
    claim_service.claim(world.ctx, b, ClaimInput(paths=["x.py"], intent="j", branch="b2"))
    t.join(20)
    live_events = results["live"]
    assert [e["type"] for e in live_events] == ["claim.created", "claim.contested"]
    assert all(e["id"] > start for e in live_events)

    # Reconnect as a browser would: Last-Event-ID resumes exactly after the last seen event.
    claim_service.claim(world.ctx, b, ClaimInput(paths=["y.py"], intent="k", branch="b2"))
    resumed = _read_events(f"{live.url}/stream?project={world.project}",
                           {**auth, "Last-Event-ID": str(live_events[0]["id"])}, want=2)
    assert resumed[0]["id"] == live_events[1]["id"]
    assert resumed[1]["type"] == "claim.created" and resumed[1]["data"]["payload"]["claim"]["paths"][0]["path"] == "y.py"


def test_stream_requires_auth(world, live):
    r = httpx.get(f"{live.url}/stream?project={world.project}", timeout=5)
    assert r.status_code == 401


def test_dashboard_login_cookie_flow(world):
    world.human("root", admin=True)
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        r = client.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert "Personal token" in client.get("/login").text
        assert client.post("/login", json={"token": "nope-nope-nope"}).status_code == 401
        r = client.post("/login", json={"token": world.tokens["root"]})
        assert r.status_code == 200
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        page = client.get("/")
        assert page.status_code == 200 and "dashboard(&#34;demo&#34;, true)" in page.text
        assert "cdn.jsdelivr.net" not in page.text
        assert "db/schema.sql" in page.text  # protected paths are marked
        # cookie auth also works for the JSON API the page uses
        assert client.get("/events?project=demo").status_code == 200
        for asset in ("/static/app.js", "/static/reducer.js", "/static/style.css",
                      "/static/vendor/cytoscape.min.js", "/static/vendor/alpine.min.js"):
            assert client.get(asset).status_code == 200
        client.post("/logout")
        assert client.get("/", follow_redirects=False).status_code == 303


def test_cookie_auth_state_changes_need_csrf_header(world):
    """SameSite=Strict still sends the cookie from same-site origins, so POSTs need a custom header."""
    world.human("root", admin=True)
    a, b = world.agent("asha"), world.agent("ben")
    claim_service.claim(world.ctx, a, ClaimInput(paths=["x.py"], intent="i", branch="b1"))
    attempt = claim_service.claim(world.ctx, b, ClaimInput(paths=["x.py"], intent="j", branch="b2"))["attempt_id"]
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        client.post("/login", json={"token": world.tokens["root"]})
        # a forged form POST carries the cookie but cannot add the header
        assert client.post(f"/claims/{attempt}/force").status_code == 403
        assert "claim.forced" not in world.event_types()
        assert client.get("/events?project=demo").status_code == 200  # safe methods are unaffected
        r = client.post(f"/claims/{attempt}/force", headers={"X-AVCS-CSRF": "1"})
        assert r.status_code == 200 and r.json()["ok"] is True
    # bearer-token clients (CLI, MCP, CI) never need the header
    with TestClient(app) as client:
        auth = {"Authorization": f"Bearer {world.tokens['root']}"}
        assert client.post(f"/claims/{attempt}/force", headers=auth).json()["already"] is True


def test_dashboard_admin_notice_policies_and_sync(world):
    world.human("root", admin=True)
    a = world.agent("asha", "antigravity", label="feat-a")
    app = create_app(ctx=world.ctx, inline_analysis=True)

    # Non-admin member cannot send agent notice and sees isAdmin=false on dashboard
    with TestClient(app) as member_client:
        member_client.post("/login", json={"token": world.tokens["asha"]})
        page = member_client.get("/")
        assert 'dashboard("demo", false' in page.text or "dashboard(&#34;demo&#34;, false" in page.text
        assert member_client.post(
            f"/agents/{a.agent_id}/notice",
            json={"message": "hi"},
            headers={"X-AVCS-CSRF": "1"},
        ).status_code == 403

    # Admin cookie flow: send notice to agent, get/put policies, trigger sync
    with TestClient(app) as admin_client:
        admin_client.post("/login", json={"token": world.tokens["root"]})
        page = admin_client.get("/")
        assert "Live Demo Presenter Checklist" in page.text
        assert "Send notice" in page.text

        # Missing CSRF header -> 403
        assert admin_client.post(f"/agents/{a.agent_id}/notice", json={"message": "Pause auth"}).status_code == 403
        sent = admin_client.post(
            f"/agents/{a.agent_id}/notice",
            json={"message": "Pause auth"},
            headers={"X-AVCS-CSRF": "1"},
        )
        assert sent.status_code == 200
        assert sent.json()["payload"]["message"] == "Pause auth"

        pol = admin_client.get("/projects/demo/policies").json()
        assert pol["max_exclusive_paths"] == 25
        upd = admin_client.put(
            "/projects/demo/policies",
            json={"require_claim": True, "protected": ["*.lock"]},
            headers={"X-AVCS-CSRF": "1"},
        )
        assert upd.status_code == 200 and upd.json()["require_claim"] is True

        sync = admin_client.post("/admin/sync?project=demo", json={}, headers={"X-AVCS-CSRF": "1"})
        assert sync.status_code == 200 and sync.json()["ok"] is True

    # Agent receives the admin notice in inbox
    from server.services import notice_service
    inbox = notice_service.inbox(world.ctx, a)
    assert len(inbox) == 1 and "Pause auth" in inbox[0]["payload"]["summary"]


def test_dashboard_browser_agent_session_connect_and_claim(world):
    """Any authenticated user can connect an agent session from the dashboard and claim/release paths."""
    world.human("asha")
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        client.post("/login", json={"token": world.tokens["asha"]})
        page = client.get("/")
        assert page.status_code == 200
        assert "Connect Agent Session" in page.text

        # Missing CSRF header is rejected for cookie-authenticated session creation
        assert client.post("/agents/session", json={"project": "demo", "tool": "antigravity"}).status_code == 403

        sess = client.post(
            "/agents/session",
            json={"project": "demo", "tool": "antigravity", "label": "feat/ui"},
            headers={"X-AVCS-CSRF": "1"},
        )
        assert sess.status_code == 200
        agent_id = sess.json()["agent_id"]

        claim = client.post(
            "/claims",
            json={"paths": ["app/ui.py"], "intent": "Wire session UI", "mode": "exclusive", "branch": "feat/ui"},
            headers={"X-AVCS-CSRF": "1", "X-Agent-Id": agent_id},
        )
        assert claim.status_code == 200 and claim.json()["status"] == "granted"
        claim_id = claim.json()["claim_id"]

        released = client.post(
            f"/claims/{claim_id}/release",
            json={"summary": "done"},
            headers={"X-AVCS-CSRF": "1", "X-Agent-Id": agent_id},
        )
        assert released.status_code == 200 and released.json()["ok"] is True
