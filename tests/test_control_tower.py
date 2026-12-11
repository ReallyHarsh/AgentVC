"""Active Control Tower: mid-flight priority directives, one-click pause/resume, and push blocking."""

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
from tests.fixtures.gitrepo import commit_all, git, write


def _bearer(world, name: str, admin: bool = False, agent_id: str | None = None) -> dict[str, str]:
    world.human(name, admin=admin)
    h = {"Authorization": f"Bearer {world.tokens[name]}"}
    if agent_id:
        h["X-Agent-Id"] = agent_id
    return h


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


def test_priority_directive_returned_in_claim_check_and_heartbeat_mcp(world, live, repos):
    import anyio

    world.human("root", admin=True)
    world.human("asha")
    git(repos.work, "checkout", "-q", "-b", "feat-steer")

    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        root_hdr = {"Authorization": f"Bearer {world.tokens['root']}"}

        async def scenario():
            params = _mcp_params(live, world, repos, "asha", "antigravity")
            async with stdio_client(params) as (read, write_stream):
                async with ClientSession(read, write_stream) as session:
                    await session.initialize()
                    tools = {t.name for t in (await session.list_tools()).tools}
                    assert {"claim", "check", "heartbeat"} <= tools

                    # 1. Agent claims a file -> gets claim_id
                    claimed = _mcp_payload(await session.call_tool("claim", {
                        "paths": ["app/auth.py"], "intent": "Implement auth",
                    }))
                    assert claimed["status"] == "granted"
                    assert claimed["priority_directives"] == []
                    claim_id = claimed["claim_id"]

                    # Find registered agent_id
                    agents = client.get(f"/agents?project={world.project}", headers=root_hdr).json()
                    agent_id = agents[0]["agent_id"]

                    # 2. Admin sends a normal info notice and then a high-priority directive
                    assert client.post(
                        f"/agents/{agent_id}/notice",
                        json={"message": "FYI check lint", "kind": "info"},
                        headers=root_hdr,
                    ).status_code == 200
                    res = client.post(
                        f"/agents/{agent_id}/notice",
                        json={"message": "Use JWT instead of session cookies", "kind": "directive"},
                        headers=root_hdr,
                    )
                    assert res.status_code == 200
                    assert res.json()["priority"] == "high"

                    # 3. check, heartbeat, and claim all surface priority_directives immediately (sorted first)
                    chk = _mcp_payload(await session.call_tool("check", {"paths": ["app/user.py"]}))
                    assert len(chk["priority_directives"]) == 1
                    assert "Use JWT instead of session cookies" in chk["priority_directives"][0]["summary"]
                    assert chk["unread_notices"][0]["priority"] == "high"

                    hb = _mcp_payload(await session.call_tool("heartbeat", {"claim_id": claim_id}))
                    assert hb["ok"] is True
                    assert len(hb["priority_directives"]) == 1
                    assert "Use JWT instead of session cookies" in hb["priority_directives"][0]["summary"]

                    clm2 = _mcp_payload(await session.call_tool("claim", {
                        "paths": ["app/user.py"], "intent": "Pivot to JWT",
                    }))
                    assert len(clm2["priority_directives"]) == 1

                    # 4. Reading inbox clears unread directives
                    msgs = _mcp_payload(await session.call_tool("inbox", {"mark_read": True}))
                    assert len(msgs) == 2
                    hb2 = _mcp_payload(await session.call_tool("heartbeat", {"claim_id": claim_id}))
                    assert hb2["priority_directives"] == []

        anyio.run(scenario)


def test_pause_and_revoke_block_git_push_via_verify(world, live, repos, tmp_path):
    admin_hdr = _bearer(world, "root", admin=True)
    world.human("ben")

    ben_repo = repos.clone("ben")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AVCS_", "GITHUB_"))}
    env.update({
        "AVCS_SERVER_URL": live.url,
        "AVCS_TOKEN": world.tokens["ben"],
        "AVCS_PROJECT": world.project,
        "AVCS_HOME": str(tmp_path / "home"),
    })
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

    avcs_bin = str(Path(sys.executable).parent / "avcs")
    assert subprocess.run([avcs_bin, "init", "--server", live.url, "--project", world.project],
                          cwd=ben_repo, env=env, capture_output=True, text=True).returncode == 0
    git(ben_repo, "checkout", "-q", "-b", "feat-runaway")

    clm = subprocess.run([avcs_bin, "claim", "app/tasks.py", "-i", "Runaway edits", "--json"],
                         cwd=ben_repo, env=env, capture_output=True, text=True)
    assert clm.returncode == 0, clm.stderr
    claim_id = json.loads(clm.stdout)["claim_id"]

    with world.storage.read() as uow:
        agent_id = uow.claims.get(claim_id).agent_id

    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        # Admin pauses the runaway agent
        p = client.post(f"/agents/{agent_id}/pause", json={"reason": "runaway edits"}, headers=admin_hdr)
        assert p.status_code == 200 and p.json()["paused"] is True

        # Heartbeat is frozen and returns the pause directive
        ben_hdr = {**_bearer(world, "ben"), "X-Agent-Id": agent_id}
        hb = client.post(f"/claims/{claim_id}/heartbeat", headers=ben_hdr).json()
        assert hb["ok"] is False and hb["status"] == "paused" and hb["paused"] is True
        assert hb["priority_directives"]

        # New claims are refused with directive details
        refused = client.post("/claims", json={"paths": ["app/other.py"], "intent": "more", "branch": "feat-runaway"},
                              headers=ben_hdr)
        assert refused.status_code == 403 and refused.json()["paused"] is True

        # Next git push is IMMEDIATELY blocked by pre-push -> avcs verify
        write(ben_repo, "app/tasks.py", "# runaway commit\n")
        commit_all(ben_repo, "runaway commit")
        blocked_push = subprocess.run(["git", "push", "-q", "origin", "feat-runaway"],
                                      cwd=ben_repo, env=env, capture_output=True, text=True, timeout=60)
        assert blocked_push.returncode != 0
        assert "paused" in blocked_push.stderr.lower()

        # Admin resumes -> git push succeeds
        res = client.post(f"/agents/{agent_id}/resume", headers=admin_hdr)
        assert res.status_code == 200 and res.json()["paused"] is False
        ok_push = subprocess.run(["git", "push", "-q", "origin", "feat-runaway"],
                                 cwd=ben_repo, env=env, capture_output=True, text=True, timeout=60)
        assert ok_push.returncode == 0, ok_push.stderr

        # Admin revokes -> next git push is ALSO immediately blocked (403 is a hard fail in avcs verify)
        rev = client.post(f"/agents/{agent_id}/revoke", json={"reason": "emergency kill"}, headers=admin_hdr)
        assert rev.status_code == 200 and rev.json()["revoked"] is True
        write(ben_repo, "app/tasks.py", "# post-revoke commit\n")
        commit_all(ben_repo, "post-revoke")
        revoked_push = subprocess.run(["git", "push", "-q", "origin", "feat-runaway"],
                                      cwd=ben_repo, env=env, capture_output=True, text=True, timeout=60)
        assert revoked_push.returncode != 0
        assert "revoked" in revoked_push.stderr.lower()


def test_dashboard_renders_control_tower_ui(world):
    world.human("root", admin=True)
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        client.post("/login", json={"token": world.tokens["root"]})
        page = client.get("/")
        assert page.status_code == 200
        assert "Control Tower:" in page.text
        assert "Pause / Freeze Lease" in page.text
        assert "Priority Directive" in page.text
