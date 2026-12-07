"""avcs-mcp over real stdio, driven by the official MCP client SDK.

Two MCP server processes act as two different agent tools. This exercises the MCP
protocol path end to end; it does not replace testing with the real agent products.
"""

from __future__ import annotations

import json
import os
import sys

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from tests.fixtures.gitrepo import git


def _params(live, world, repos, human: str, tool: str) -> StdioServerParameters:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AVCS_")}
    env.update({"AVCS_SERVER_URL": live.url, "AVCS_TOKEN": world.tokens[human], "AVCS_PROJECT": world.project,
                "AVCS_TOOL": tool, "AVCS_REPO": str(repos.work)})
    return StdioServerParameters(command=sys.executable, args=["-m", "avcs_mcp"], env=env, cwd=str(repos.work))


def _payload(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        data = result.structured_content
        return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data
    return json.loads(result.content[0].text)


async def _session_run(params, fn):
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


def test_two_tools_claim_edit_release_via_mcp(world, live, repos):
    world.human("asha")
    world.human("ben")
    git(repos.work, "checkout", "-q", "-b", "feat-mcp")

    async def scenario():
        async def agent_a(s: ClientSession):
            tools = {t.name for t in (await s.list_tools()).tools}
            assert {"get_ledger", "claim", "check", "declare_interface_change", "inbox", "release",
                    "log_decision", "get_brief"} <= tools
            ledger = _payload(await s.call_tool("get_ledger", {}))
            assert ledger["project"] == world.project
            res = _payload(await s.call_tool("claim", {"paths": ["app/auth.py"], "intent": "Add JWT auth"}))
            assert res["status"] == "granted"
            return res["claim_id"]

        claim_id = await _session_run(_params(live, world, repos, "asha", "codex"), agent_a)

        async def agent_b(s: ClientSession):
            res = _payload(await s.call_tool("claim", {"paths": ["app/auth.py"], "intent": "Refactor"}))
            assert res["status"] == "contested"
            held = res["conflicts"][0]
            assert held["held_by"]["human"] == "asha" and held["held_by"]["tool"] == "codex"
            assert held["intent"] == "Add JWT auth"
            # picks other work instead
            other = _payload(await s.call_tool("claim", {"paths": ["app/tasks.py"], "intent": "Paginate"}))
            assert other["status"] == "granted"
            brief = _payload(await s.call_tool("get_brief", {"task": "auth", "paths": ["app/auth.py"]}))
            assert "asha (codex)" in brief
            prompts = {p.name for p in (await s.list_prompts()).prompts}
            assert "task_start" in prompts
            return other["claim_id"]

        b_claim = await _session_run(_params(live, world, repos, "ben", "claude_code"), agent_b)

        # agent A edits and releases
        (repos.work / "app" / "auth.py").write_text("def get_current_user(request):\n    return None\n")

        async def agent_a_release(s: ClientSession):
            return _payload(await s.call_tool("release", {"claim_id": claim_id, "summary": "JWT added"}))

        done = await _session_run(_params(live, world, repos, "asha", "codex"), agent_a_release)
        assert done["status"] == "done"
        return b_claim

    anyio.run(scenario)
    with world.storage.read() as uow:
        agents = {a.tool for a in uow.agents.list(world.project)}
    assert agents == {"codex", "claude_code"}
    types = world.event_types()
    assert types.count("claim.created") == 2 and "claim.contested" in types and "claim.released" in types


def test_mcp_reports_missing_configuration(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AVCS_")}
    env["AVCS_HOME"] = str(tmp_path)
    params = StdioServerParameters(command=sys.executable, args=["-m", "avcs_mcp"], env=env, cwd=str(tmp_path))

    async def run(s: ClientSession):
        result = await s.call_tool("get_ledger", {})
        assert result.is_error
        assert "not configured" in result.content[0].text

    anyio.run(_session_run, params, run)
