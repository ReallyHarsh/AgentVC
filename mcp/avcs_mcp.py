"""avcs-mcp: stdio MCP server exposing the AgentVCS ledger to coding agents.

A thin shim over the REST API. It reads `.avcs/config.yml` (from AVCS_REPO or the current
directory), the user's token (AVCS_TOKEN or ~/.avcs/credentials.json) and fills in the
branch and base commit from the working tree.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from cli.client import ApiError, AvcsClient, Unreachable, format_api_error, pair_with_passkey
from cli.workspace import (
    Workspace, WorkspaceError, expand_paths, load_workspace, save_cached_agent_id,
    save_credentials, session_cache_key,
)

INSTRUCTIONS = (
    "AgentVCS coordinates agents editing the same repository. If not yet connected and your user "
    "gives you a passkey (e.g. AVCS-XXXX-XXXX-XXXX), call connect_with_passkey first. "
    "Call get_ledger at task start, "
    "claim files before editing with working_summary and symbols (if 'contested', read "
    "holder_context to understand what the holder is changing and do NOT edit those paths), "
    "call update_context as you edit or discover caller assumptions, call "
    "declare_interface_change before committing a changed signature/route/schema, check inbox "
    "every few steps, and release with a summary when done. "
    "CRITICAL: Every claim, check, and heartbeat response returns unread_notices and "
    "priority_directives; if any priority_directives appear, obey them immediately on your next turn."
)

server = MCPServer(name="agentvcs", instructions=INSTRUCTIONS)
_state: dict[str, Any] = {}


def _workspace() -> Workspace:
    if "ws" not in _state:
        _state["ws"] = load_workspace()
    return _state["ws"]


def _client() -> AvcsClient:
    if "client" not in _state:
        ws = _workspace()
        missing = [name for name, value in (("server_url", ws.server_url), ("token", ws.token),
                                            ("project", ws.project)) if not value]
        if missing:
            raise ToolError(f"AgentVCS is not configured ({', '.join(missing)} missing). Run `avcs init` "
                               "and `avcs login`, or set AVCS_SERVER_URL / AVCS_TOKEN / AVCS_PROJECT.")
        _state["client"] = AvcsClient.from_workspace(ws)
    return _state["client"]


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Unreachable as exc:
        raise ToolError(f"{exc}. Tell your human; do not edit contested files meanwhile.") from exc
    except ApiError as exc:
        server_url = _state["ws"].server_url if "ws" in _state else ""
        msg = format_api_error(exc, server_url)
        if isinstance(exc.detail, dict) and exc.detail.get("priority_directives"):
            directives = "; ".join(d.get("summary", "") for d in exc.detail["priority_directives"] if d.get("summary"))
            if directives:
                msg = f"{msg} | PRIORITY DIRECTIVES: {directives}"
        raise ToolError(msg) from exc
    except WorkspaceError as exc:
        raise ToolError(str(exc)) from exc


def _paths(paths: list[str]) -> list[str]:
    return _call(expand_paths, paths, _workspace().root)


@server.tool()
def connect_with_passkey(
    passkey: str,
    server_url: str = "",
    tool: str = "",
    label: str = "",
) -> dict:
    """Connect this agent to an AgentVCS server using a single-use passkey from the dashboard.

    Works even before AVCS_TOKEN is configured. Stores the scoped agent token in
    ~/.avcs/credentials.json and activates the session for all subsequent MCP calls.
    """
    ws = _workspace()
    target_url = (server_url or ws.server_url or "").strip().rstrip("/")
    if not target_url:
        raise ToolError("server_url is required (pass server_url or set AVCS_SERVER_URL / .avcs/config.yml)")
    res = _call(pair_with_passkey, target_url, passkey, tool or None, label or None)
    token = res["token"]
    project = res["project"]
    resolved_tool = res["tool"]
    resolved_label = res.get("label")
    save_credentials(target_url, token)
    key = session_cache_key(target_url, project, resolved_tool, resolved_label, token)
    if (ws.root / ".avcs").is_dir():
        save_cached_agent_id(ws.root, key, res["agent_id"])
    new_ws = Workspace(
        root=ws.root, server_url=target_url, project=project, token=token,
        tool=resolved_tool, label=resolved_label, config=ws.config,
    )
    client = AvcsClient.from_workspace(new_ws)
    client.agent_id = res["agent_id"]
    _state["ws"] = new_ws
    _state["client"] = client
    return {
        "connected": True,
        "server_url": target_url,
        "project": project,
        "human": res["human"],
        "tool": resolved_tool,
        "label": resolved_label,
        "agent_id": res["agent_id"],
    }


@server.tool()
def get_ledger(project: str | None = None) -> dict:
    """Active claims, recent interface contracts, decisions and events. Call at the start of every task."""
    client = _client()
    if project and project != client.project:
        raise ToolError(f"this MCP server is configured for project {client.project!r}")
    return _call(client.ledger)


@server.tool()
def claim(
    paths: list[str],
    intent: str,
    task: str = "",
    mode: str = "exclusive",
    working_summary: str = "",
    symbols: list[str] | None = None,
    assumptions: str = "",
    progress: str | None = None,
) -> dict:
    """Claim files or folders (`dir/`) before editing, optionally attaching working context (`working_summary`,
    `symbols`, `assumptions`, `progress`). If 'contested', inspect `holder_context` and do NOT edit those paths."""
    ws = _workspace()
    ctx_payload: dict[str, Any] = {}
    if working_summary:
        ctx_payload["working_summary"] = working_summary
    if symbols:
        ctx_payload["symbols"] = symbols
    if assumptions:
        ctx_payload["assumptions"] = assumptions
    if progress:
        ctx_payload["progress"] = progress
    return _call(_client().claim, _paths(paths), intent, task, mode, ws.branch(), ws.base_sha(),
                 None, ctx_payload or None)


@server.tool()
def update_context(
    claim_id: str,
    working_summary: str = "",
    symbols: list[str] | None = None,
    assumptions: str = "",
    progress: str | None = None,
) -> dict:
    """Update the live working context on your active claim (symbols touched, assumptions for callers, stage).
    progress: exploring | editing | testing | ready_to_release."""
    return _call(_client().update_context, claim_id, working_summary, symbols, assumptions, progress)


@server.tool()
def check(paths: list[str]) -> dict:
    """Cheap 'may I touch this?' without claiming. Returns allowed, who holds what, and `priority_directives`."""
    return _call(_client().check, _paths(paths))


@server.tool()
def heartbeat(claim_id: str) -> dict:
    """Renew an active claim's lease and fetch any unread `priority_directives` / `unread_notices`."""
    return _call(_client().heartbeat, claim_id)


@server.tool()
def declare_interface_change(
    old_symbol: str,
    kind: str,
    before: str,
    after: str,
    new_symbol: str | None = None,
) -> dict:
    """Declare a change to a function signature, API route, schema or config BEFORE committing it.

    Pass the EXISTING (pre-change) symbol name or file path currently in the repository as `old_symbol`
    so callers can be located. If renamed, also pass `new_symbol` for display.
    kind: signature | route | schema | config | other.
    """
    return _call(_client().declare, old_symbol, kind, before, after, None, _workspace().branch(), new_symbol)


@server.tool()
def inbox(mark_read: bool = True) -> list:
    """Notices for you: interface changes affecting your files, overlaps, takeovers, approvals."""
    return _call(_client().inbox, mark_read)


@server.tool()
def release(claim_id: str, summary: str) -> dict:
    """Release a claim when finished, with a short handoff summary of what changed."""
    return _call(_client().release, claim_id, summary)


@server.tool()
def log_decision(text: str) -> dict:
    """Record a decision in the shared decision log."""
    return _call(_client().decide, text)


@server.tool()
def get_brief(task: str, paths: list[str] | None = None) -> str:
    """Situational brief for a task: overlapping and nearby claims, contracts, notices, decisions."""
    return _call(_client().brief, task, _paths(paths) if paths else [])

@server.tool()
def publish_context(key: str, value: Any, ttl_seconds: int | None = None) -> dict:
    """Publish shared context (API contracts, schema notes, decisions) to Redis and broadcast a live alert."""
    return _call(_client().publish_context, key, value, ttl_seconds)


@server.tool()
def get_context(key: str) -> dict:
    """Read the latest shared context value for a key from Redis before starting edits."""
    return _call(_client().get_context, key)

@server.prompt()
def task_start(task: str, paths: str = "") -> str:
    """Start a task with the AgentVCS protocol and a situational brief for the given paths."""
    path_list = [p.strip() for p in paths.split(",") if p.strip()]
    brief = get_brief(task, path_list)
    return f"{INSTRUCTIONS}\n\n{brief}"


@server.resource("avcs://ledger", name="ledger", mime_type="application/json")
def ledger_resource() -> str:
    """Current ledger snapshot as JSON."""
    return json.dumps(_call(_client().ledger), indent=2)


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    server.run("stdio")


if __name__ == "__main__":
    main()
