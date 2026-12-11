"""Contextual claims: mid-flight working context, conflict understanding, briefs, and shared-holder notices."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from server.main import create_app
from tests.fixtures.gitrepo import git


def _bearer(world, name: str, agent_id: str | None = None) -> dict[str, str]:
    world.human(name)
    h = {"Authorization": f"Bearer {world.tokens[name]}"}
    if agent_id:
        h["X-Agent-Id"] = agent_id
    return h


def _session(client: TestClient, world, name: str, tool: str, label: str) -> tuple[str, dict[str, str]]:
    r = client.post("/agents/session", json={"project": world.project, "tool": tool, "label": label},
                    headers=_bearer(world, name))
    assert r.status_code == 200, r.text
    aid = r.json()["agent_id"]
    return aid, _bearer(world, name, aid)


def _mcp_params(live, world, repos, human: str, tool: str) -> StdioServerParameters:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AVCS_")}
    env.update({
        "AVCS_SERVER_URL": live.url,
        "AVCS_TOKEN": world.tokens[human],
        "AVCS_PROJECT": world.project,
        "AVCS_TOOL": tool,
        "AVCS_REPO": str(repos.work),
    })
    return StdioServerParameters(command=sys.executable, args=["-m", "avcs_mcp"], env=env, cwd=str(repos.work))


def _mcp_payload(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        data = result.structured_content
        return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data
    if len(result.content) > 1:
        return [json.loads(c.text) for c in result.content]
    return json.loads(result.content[0].text)


def test_claim_context_enriched_conflicts_brief_and_shared_notifications(world):
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        _, a_hdr = _session(client, world, "asha", "codex", "feat-a")
        _, b_hdr = _session(client, world, "ben", "claude_code", "feat-b")

        # 1. Asha claims app/auth.py with initial working context
        r = client.post("/claims", json={
            "paths": ["app/auth.py"],
            "intent": "Migrate auth to JWT",
            "branch": "feat-a",
            "context": {
                "working_summary": "Replacing token string parsing with FastAPI Request + JWT",
                "symbols": ["get_current_user"],
                "assumptions": "Callers must pass Request instead of raw token",
                "progress": "exploring",
            },
        }, headers=a_hdr)
        assert r.status_code == 200, r.text
        claim_id = r.json()["claim_id"]
        assert r.json()["context"]["symbols"] == ["get_current_user"]
        assert r.json()["context"]["progress"] == "exploring"

        # 2. Mid-flight context update emits event and updates stored context
        upd = client.post(f"/claims/{claim_id}/context", json={
            "working_summary": "Switched get_current_user to decode Bearer JWT from Request headers",
            "symbols": ["get_current_user", "verify_jwt"],
            "assumptions": "Returns User(id, role) or raises HTTPException(401)",
            "progress": "editing",
        }, headers=a_hdr)
        assert upd.status_code == 200, upd.text
        assert upd.json()["context"]["progress"] == "editing"
        assert upd.json()["context"]["symbols"] == ["get_current_user", "verify_jwt"]
        assert "claim.context_updated" in world.event_types()

        # 3. Ben tries to claim app/auth.py -> contested with Asha's live holder_context
        contested = client.post("/claims", json={
            "paths": ["app/auth.py"],
            "intent": "Add OAuth helper",
            "branch": "feat-b",
        }, headers=b_hdr).json()
        assert contested["status"] == "contested"
        hc = contested["conflicts"][0]["holder_context"]
        assert hc["symbols"] == ["get_current_user", "verify_jwt"]
        assert "Bearer JWT" in hc["working_summary"]
        assert "get_current_user" in contested["suggestion"]

        # 4. Ben runs check & get_brief -> sees Asha's holder_context
        chk = client.post("/claims/check", json={"paths": ["app/auth.py"]}, headers=b_hdr).json()
        assert chk["allowed"] is False
        assert chk["held_by"][0]["holder_context"]["assumptions"] == "Returns User(id, role) or raises HTTPException(401)"

        brief = client.post("/brief", json={"task": "Update tasks", "paths": ["app/auth.py"]}, headers=b_hdr).text
        assert "symbols: get_current_user, verify_jwt" in brief
        assert "working on: Switched get_current_user" in brief
        assert "assumptions: Returns User(id, role)" in brief

        # 5. Ben takes a shared claim on app/auth.py; when Asha updates assumptions again, Ben is notified
        shared = client.post("/claims", json={
            "paths": ["app/auth.py"],
            "intent": "Read user from auth",
            "mode": "shared",
            "branch": "feat-b",
        }, headers=b_hdr)
        assert shared.status_code == 200

        client.post(f"/claims/{claim_id}/context", json={
            "assumptions": "get_current_user now also sets request.state.user",
            "progress": "testing",
        }, headers=a_hdr)
        inbox = client.get("/inbox?mark_read=true", headers=b_hdr).json()
        assert any("request.state.user" in n["payload"]["summary"] for n in inbox)

        # 6. Asha releases; Ben's next brief includes "Recently released context"
        rel = client.post(f"/claims/{claim_id}/release", json={
            "summary": "JWT auth migrated and unit tested",
            "context": {"progress": "ready_to_release"},
        }, headers=a_hdr)
        assert rel.status_code == 200
        brief_after = client.post("/brief", json={"task": "Follow-up", "paths": ["app/auth.py"]}, headers=b_hdr).text
        assert "Recently released context" in brief_after
        assert "JWT auth migrated and unit tested" in brief_after


def test_mcp_claim_and_update_context_roundtrip(world, live, repos):
    import anyio

    world.human("asha")
    world.human("ben")
    git(repos.work, "checkout", "-q", "-b", "feat-ctx")

    async def scenario():
        async def agent_a(s: ClientSession):
            tools = {t.name for t in (await s.list_tools()).tools}
            assert "update_context" in tools
            res = _mcp_payload(await s.call_tool("claim", {
                "paths": ["app/auth.py"],
                "intent": "Refactor auth",
                "working_summary": "Auditing token checks",
                "symbols": ["get_current_user"],
                "progress": "exploring",
            }))
            assert res["status"] == "granted"
            upd = _mcp_payload(await s.call_tool("update_context", {
                "claim_id": res["claim_id"],
                "working_summary": "Migrating to JWT cookies",
                "assumptions": "Cookie name is session_jwt",
                "progress": "editing",
            }))
            assert upd["ok"] is True
            assert upd["context"]["assumptions"] == "Cookie name is session_jwt"

        async with stdio_client(_mcp_params(live, world, repos, "asha", "codex")) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await agent_a(s)

        async def agent_b(s: ClientSession):
            res = _mcp_payload(await s.call_tool("claim", {
                "paths": ["app/auth.py"],
                "intent": "Edit auth",
            }))
            assert res["status"] == "contested"
            assert res["conflicts"][0]["holder_context"]["assumptions"] == "Cookie name is session_jwt"
            brief = _mcp_payload(await s.call_tool("get_brief", {
                "task": "Auth integration",
                "paths": ["app/auth.py"],
            }))
            assert "Migrating to JWT cookies" in brief

        async with stdio_client(_mcp_params(live, world, repos, "ben", "claude_code")) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await agent_b(s)

    anyio.run(scenario)


def test_cli_claim_with_context_and_context_command(world, live, repos, tmp_path):
    world.human("asha")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AVCS_", "GITHUB_"))}
    env.update({
        "AVCS_SERVER_URL": live.url,
        "AVCS_TOKEN": world.tokens["asha"],
        "AVCS_PROJECT": world.project,
        "AVCS_HOME": str(tmp_path / "home"),
    })
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    avcs_bin = str(Path(sys.executable).parent / "avcs")

    assert subprocess.run([avcs_bin, "init", "--server", live.url, "--project", world.project],
                          cwd=repos.work, env=env, capture_output=True, text=True).returncode == 0
    git(repos.work, "checkout", "-q", "-b", "feat-cli-ctx")

    clm = subprocess.run(
        [avcs_bin, "claim", "app/auth.py", "-i", "Refactor auth",
         "-m", "Updating session parser", "--symbols", "get_current_user,parse_jwt", "--json"],
        cwd=repos.work, env=env, capture_output=True, text=True,
    )
    assert clm.returncode == 0, clm.stderr
    data = json.loads(clm.stdout)
    cid = data["claim_id"]
    assert data["context"]["symbols"] == ["get_current_user", "parse_jwt"]

    upd = subprocess.run(
        [avcs_bin, "context", cid, "-m", "Done editing parser", "--progress", "testing"],
        cwd=repos.work, env=env, capture_output=True, text=True,
    )
    assert upd.returncode == 0, upd.stderr
    assert "stage=testing" in upd.stdout
