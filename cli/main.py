"""`avcs` command line: the universal fallback for any agent that can run shell commands.

Exit codes: 0 ok/granted, 1 verify violation or error, 3 contested, 4 needs approval.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

import typer

from cli.client import ApiError, AvcsClient, Unreachable, format_api_error, pair_with_passkey
from cli.workspace import (
    WorkspaceError, changed_files, expand_paths, load_workspace, push_ranges, save_cached_agent_id,
    save_credentials, session_cache_key, staged_files, git,
)

app = typer.Typer(help="AgentVCS: claim files before editing, see who holds what.", no_args_is_help=True,
                  add_completion=False)
hooks_app = typer.Typer(help="Install or remove AgentVCS Git hooks.", no_args_is_help=True)
config_app = typer.Typer(help="Manage workspace configuration.", no_args_is_help=True)
webhook_app = typer.Typer(help="Simulate GitHub webhooks locally.", no_args_is_help=True)
app.add_typer(hooks_app, name="hooks")
app.add_typer(config_app, name="config")
app.add_typer(webhook_app, name="webhook")

EXIT_CONTESTED = 3
EXIT_NEEDS_APPROVAL = 4
HOOK_TIMEOUT = 5.0


def _out(data: Any, as_json: bool, text: str | None = None) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2))
    elif text is not None:
        typer.echo(text)
    else:
        typer.echo(json.dumps(data, indent=2))


def _fail(message: str, code: int = 1) -> None:
    typer.secho(message, err=True, fg=typer.colors.RED)
    raise typer.Exit(code)


def _client(timeout: float = 20.0):
    ws = load_workspace()
    if not ws.server_url:
        _fail("No server configured: run `avcs init` or set AVCS_SERVER_URL.")
    if not ws.token:
        _fail("No token: run `avcs login` or set AVCS_TOKEN.")
    if not ws.project:
        _fail("No project configured: run `avcs init` or set AVCS_PROJECT.")
    return ws, AvcsClient.from_workspace(ws, timeout=timeout)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Unreachable as exc:
        _fail(str(exc))
    except ApiError as exc:
        _fail(format_api_error(exc))
    except (WorkspaceError, ValueError) as exc:
        _fail(str(exc))


def _holder(h: dict) -> str:
    who = h.get("held_by", h)
    return f"{who.get('human')} ({who.get('tool')})"


def _print_unread(notices: list[dict[str, Any]]) -> None:
    if not notices:
        return
    high = [n for n in notices if n.get("kind") == "directive" or n.get("priority") == "high"]
    if high:
        typer.secho(f"PRIORITY DIRECTIVE ({len(high)}):", fg=typer.colors.RED, bold=True, err=True)
        for n in high[:5]:
            typer.secho(f"  >> {n.get('summary', '')}", fg=typer.colors.RED, err=True)
    normal = [n for n in notices if n not in high]
    if normal:
        typer.secho(f"NOTICE: {len(normal)} unread notice(s) — run `avcs inbox`:", fg=typer.colors.YELLOW, err=True)
        for n in normal[:5]:
            typer.secho(f"  [{n.get('kind', 'info')}] {n.get('summary', '')}", fg=typer.colors.YELLOW, err=True)


def _policy_payload(config: dict[str, Any]) -> dict[str, Any]:
    keys = ("require_claim", "protected", "max_exclusive_paths", "max_exclusive_files",
            "disallow_top_level_dir_exclusive", "lease_seconds")
    return {k: config[k] for k in keys if k in config}


@app.command()
def init(
    server: str = typer.Option(..., "--server", help="AgentVCS server URL"),
    project: str = typer.Option(..., "--project", help="Project id on the server"),
    default_branch: str = typer.Option("main", "--default-branch"),
    mcp: str = typer.Option("", "--mcp", help="Write MCP configs for: claude_code,codex,opencode,antigravity"),
    no_hooks: bool = typer.Option(False, "--no-hooks", help="Do not install Git hooks"),
    pre_commit: bool = typer.Option(False, "--pre-commit", help="Also install the pre-commit hook"),
    ci_workflow: bool = typer.Option(False, "--ci-workflow", help="Write .github/workflows/agentvcs.yml"),
    sync: bool = typer.Option(False, "--sync", help="Push .avcs/config.yml policies to the server"),
    force: bool = typer.Option(False, "--force", help="Overwrite config and foreign hooks"),
):
    """Write .avcs/config.yml, the protocol into AGENTS.md and CLAUDE.md, and the Git hooks."""
    from cli import init as init_mod

    ws = load_workspace()
    tools = [t.strip() for t in mcp.split(",") if t.strip()]
    actions = _call(init_mod.init_repo, ws.root, server.rstrip("/"), project, default_branch, tools,
                    not no_hooks, pre_commit, force, ci_workflow)
    for action in actions:
        typer.echo(f"- {action}")
    if sync:
        ws_after = load_workspace(ws.root)
        if not ws_after.token:
            _fail("Cannot --sync without a token: run `avcs login` or set AVCS_TOKEN.")
        res = _call(AvcsClient.from_workspace(ws_after).put_policies, _policy_payload(ws_after.config))
        typer.echo(f"- synced policies for {res['project']} (protected={len(res['protected'])})")
    typer.echo("Next: ask an admin to register the project on the server, then run `avcs login`.")


@app.command()
def login(
    server: Optional[str] = typer.Option(None, "--server", help="Defaults to server_url in .avcs/config.yml"),
    token: Optional[str] = typer.Option(None, "--token", help="Omit to be prompted (keeps it out of shell history)"),
):
    """Store your personal token for a server (in ~/.avcs/credentials.json)."""
    ws = load_workspace()
    url = (server or ws.server_url).strip().rstrip("/")
    if not url:
        _fail("Give --server or run inside a repo with .avcs/config.yml.")
    token = token or typer.prompt("AgentVCS token", hide_input=True)
    client = AvcsClient(url, token, ws.project or "")
    try:
        client.projects()
    except Unreachable as exc:
        _fail(str(exc))
    except ApiError as exc:
        _fail(f"Token rejected by {url}: HTTP {exc.status}")
    path = save_credentials(url, token)
    typer.echo(f"Logged in to {url}; token saved to {path}")


@app.command()
def pair(
    passkey: str = typer.Argument(..., help="Single-use passkey from the AgentVCS dashboard"),
    server: Optional[str] = typer.Option(None, "--server", help="Defaults to server_url in .avcs/config.yml"),
    tool: Optional[str] = typer.Option(None, "--tool", help="Optional tool slug override"),
    label: Optional[str] = typer.Option(None, "--label", help="Optional agent label override"),
):
    """Connect this machine/agent using a one-time passkey from the dashboard."""
    ws = load_workspace()
    url = (server or ws.server_url).strip().rstrip("/")
    if not url:
        _fail("Give --server or run inside a repo with .avcs/config.yml.")
    try:
        res = pair_with_passkey(url, passkey, tool=tool, label=label)
    except (Unreachable, ValueError) as exc:
        _fail(str(exc))
    except ApiError as exc:
        _fail(format_api_error(exc, url))
    cred_path = save_credentials(url, res["token"])
    key = session_cache_key(url, res["project"], res["tool"], res.get("label"), res["token"])
    if (ws.root / ".avcs").is_dir():
        save_cached_agent_id(ws.root, key, res["agent_id"])
    typer.echo(
        f"Paired as {res['human']} ({res['tool']}"
        + (f" / {res['label']}" if res.get("label") else "")
        + f") on project '{res['project']}' (agent_id: {res['agent_id']})."
    )
    typer.echo(f"Scoped token saved to {cred_path}")


@app.command()
def status(as_json: bool = typer.Option(False, "--json")):
    """Show active claims, recent contracts and decisions (same as MCP get_ledger)."""
    ws, client = _client()
    ledger = _call(client.ledger)
    if as_json:
        _out(ledger, True)
        return
    typer.echo(f"Project {ledger['project']} (protected: {', '.join(ledger['protected']) or 'none'})")
    if not ledger["claims"]:
        typer.echo("No active claims.")
    for c in ledger["claims"]:
        paths = ", ".join(f"{p['path']}{'' if p['mode'] == 'exclusive' else ' (shared)'}" for p in c["paths"])
        typer.echo(f"[{c['status']}] {c['id']} {c['human']} ({c['tool']}) on {c['branch'] or '-'}: {paths}\n"
                   f"    intent: {c['intent']}  lease until {c['lease_expires_at']}")
    for k in ledger["contracts"][:5]:
        typer.echo(f"contract [{k['status']}] {k['kind']} {k['target']}: {k['before']} -> {k['after']}")
    for d in ledger["decisions"][:5]:
        typer.echo(f"decision: {d['text']}")


def _print_holder_context(ctx_data: dict[str, Any] | None) -> None:
    if not ctx_data:
        return
    parts: list[str] = []
    if ctx_data.get("progress"):
        parts.append(f"stage={ctx_data['progress']}")
    if ctx_data.get("symbols"):
        parts.append(f"symbols={', '.join(ctx_data['symbols'])}")
    if ctx_data.get("working_summary"):
        parts.append(f"working={ctx_data['working_summary']}")
    if ctx_data.get("assumptions"):
        parts.append(f"assumptions={ctx_data['assumptions']}")
    if parts:
        typer.echo(f"    context: {' | '.join(parts)}")


@app.command()
def claim(
    paths: list[str] = typer.Argument(..., help="Files, folders or globs (expanded locally)"),
    intent: str = typer.Option(..., "--intent", "-i"),
    task: str = typer.Option("", "--task", "-t"),
    shared: bool = typer.Option(False, "--shared", help="Depend on these paths instead of editing them"),
    lease: Optional[int] = typer.Option(None, "--lease", help="Lease seconds"),
    summary: str = typer.Option("", "--summary", "-m", help="Initial working summary for other agents"),
    symbols: str = typer.Option("", "--symbols", help="Comma-separated symbols being modified"),
    assumptions: str = typer.Option("", "--assumptions", help="Caller/interface assumptions"),
    progress: Optional[str] = typer.Option(None, "--progress", help="exploring | editing | testing | ready_to_release"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Claim paths before editing them."""
    ws, client = _client()
    expanded = _call(expand_paths, paths, ws.root, Path.cwd())
    ctx_payload: dict[str, Any] = {}
    if summary.strip():
        ctx_payload["working_summary"] = summary.strip()
    if symbols.strip():
        ctx_payload["symbols"] = [s.strip() for s in symbols.split(",") if s.strip()]
    if assumptions.strip():
        ctx_payload["assumptions"] = assumptions.strip()
    if progress:
        ctx_payload["progress"] = progress
    result = _call(client.claim, expanded, intent, task, "shared" if shared else "exclusive",
                   ws.branch(), ws.base_sha(), lease, ctx_payload or None)
    if as_json:
        _out(result, True)
    else:
        typer.echo(f"{result['status']}: claim {result.get('claim_id') or '-'}")
        for c in result.get("conflicts", []):
            typer.echo(f"  CONFLICT {c['path']} held by {_holder(c)}: {c['intent']} "
                       f"(lease until {c['lease_expires_at']})")
            _print_holder_context(c.get("holder_context"))
        for w in result.get("warnings", []):
            typer.echo(f"  warning {w['kind']}: {w['path']}")
        if result.get("suggestion"):
            typer.echo(f"  {result['suggestion']}")
        _print_unread(result.get("unread_notices") or [])
    if result["status"] == "contested":
        raise typer.Exit(EXIT_CONTESTED)
    if result["status"] == "needs_approval":
        raise typer.Exit(EXIT_NEEDS_APPROVAL)


@app.command()
def check(paths: list[str] = typer.Argument(...), as_json: bool = typer.Option(False, "--json")):
    """Ask whether you may touch paths, without claiming them."""
    ws, client = _client()
    result = _call(client.check, _call(expand_paths, paths, ws.root, Path.cwd()))
    if as_json:
        _out(result, True)
        return
    typer.echo("allowed" if result["allowed"] else "NOT allowed")
    for h in result["held_by"]:
        typer.echo(f"  {h['path']} held ({h['mode']}) by {h['human']} ({h['tool']}): {h['intent']}")
        _print_holder_context(h.get("holder_context"))
    for p in result["protected"]:
        typer.echo(f"  {p} is protected (needs human approval)")


@app.command()
def context(
    claim_id: str,
    summary: str = typer.Option("", "--summary", "-m", help="Current working summary"),
    symbols: str = typer.Option("", "--symbols", help="Comma-separated symbols being modified"),
    assumptions: str = typer.Option("", "--assumptions", help="Caller/interface assumptions"),
    progress: Optional[str] = typer.Option(None, "--progress", help="exploring | editing | testing | ready_to_release"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Update working context on an active claim so other agents understand what you are changing."""
    _, client = _client()
    sym_list = [s.strip() for s in symbols.split(",") if s.strip()] if symbols.strip() else None
    result = _call(client.update_context, claim_id, summary, sym_list, assumptions, progress)
    if as_json:
        _out(result, True)
    else:
        typer.echo(f"updated context on {claim_id}")
        _print_holder_context(result.get("context"))
        _print_unread(result.get("unread_notices") or [])


@app.command()
def release(claim_id: str, summary: str = typer.Option("", "--summary", "-s", help="Handoff note")):
    """Release a claim with a short summary of what changed."""
    _, client = _client()
    result = _call(client.release, claim_id, summary)
    typer.echo(f"released {claim_id}: {result['status']}")


@app.command()
def inbox(peek: bool = typer.Option(False, "--peek", help="Do not mark notices as read"),
          as_json: bool = typer.Option(False, "--json")):
    """Show notices for this agent (contract changes, overlaps, takeovers)."""
    _, client = _client()
    notices = _call(client.inbox, not peek)
    if as_json:
        _out(notices, True)
        return
    if not notices:
        typer.echo("Inbox empty.")
    for n in notices:
        typer.echo(f"[{n['kind']}] {n['payload'].get('summary', '')}")


@app.command()
def declare(
    old_symbol: str = typer.Argument(..., help="Existing (pre-change) symbol (module.func) or path"),
    kind: str = typer.Option("signature", "--kind", help="signature|route|schema|config|other"),
    before: str = typer.Option("", "--before"),
    after: str = typer.Option("", "--after"),
    new_symbol: Optional[str] = typer.Option(None, "--new-symbol", help="New symbol name if renamed"),
    claim_id: Optional[str] = typer.Option(None, "--claim"),
):
    """Declare an interface change so affected agents are notified."""
    ws, client = _client()
    result = _call(client.declare, old_symbol, kind, before, after, claim_id, ws.branch(), new_symbol)
    typer.echo(f"declared contract {result['id']} ({result['status']}); blast radius is computed in the background")
    _print_unread(result.get("unread_notices") or [])


@app.command()
def decide(text: str = typer.Argument(...)):
    """Log a shared decision."""
    _, client = _client()
    result = _call(client.decide, text)
    typer.echo(f"logged decision {result['id']}")


@app.command()
def brief(paths: list[str] = typer.Argument(None), task: str = typer.Option("", "--task", "-t")):
    """Print a situational brief for a task."""
    ws, client = _client()
    expanded = _call(expand_paths, paths, ws.root, Path.cwd()) if paths else []
    typer.echo(_call(client.brief, task, expanded))


@app.command()
def verify(
    base: Optional[str] = typer.Option(None, "--base"),
    head: str = typer.Option("HEAD", "--head"),
    branch: Optional[str] = typer.Option(None, "--branch", help="Claimant branch (defaults to current)"),
    ci: bool = typer.Option(False, "--ci", help="Hard gate: fail when the server is unreachable"),
    hook: Optional[str] = typer.Option(None, "--hook", help="Run as a Git hook: pre-push"),
    staged: bool = typer.Option(False, "--staged", help="Check staged files (pre-commit)"),
    as_json: bool = typer.Option(False, "--json"),
):
    """Check changed files against the ledger. Exit 1 on violations."""

    def soft_fail(message: str) -> None:
        if ci:
            _fail(f"AgentVCS verify failed: {message}")
        typer.secho(f"AgentVCS warning: {message} (continuing; CI will enforce)", err=True,
                    fg=typer.colors.YELLOW)
        raise typer.Exit(0)

    try:
        ws = load_workspace()
        if not (ws.server_url and ws.token and ws.project):
            soft_fail("AgentVCS is not configured here (server, token or project missing)")
        client = AvcsClient.from_workspace(ws, timeout=30.0 if ci else HOOK_TIMEOUT)
        if hook == "pre-push":
            batches: dict[Optional[str], set[str]] = {}
            for br, b, h in push_ranges(ws.root, sys.stdin.read(), ws.default_branch):
                batches.setdefault(br, set()).update(changed_files(ws.root, b, h))
        elif staged:
            batches = {branch or ws.branch(): set(staged_files(ws.root))}
        else:
            if base is None:
                base = (git(ws.root, "merge-base", head, f"origin/{ws.default_branch}", check=False)
                        or git(ws.root, "merge-base", head, ws.default_branch, check=False))
                if not base:
                    soft_fail("could not determine --base")
            batches = {branch or ws.branch(): set(changed_files(ws.root, base, head))}
        results = [client.verify(br, sorted(files), ci, use_agent=not ci) for br, files in batches.items() if files]
    except typer.Exit:
        raise
    except Unreachable as exc:
        soft_fail(str(exc))
        return
    except ApiError as exc:
        if exc.status in (401, 403):
            _fail(format_api_error(exc, ws.server_url))
        soft_fail(f"server error {exc.status}: {exc.detail}")
        return
    except (WorkspaceError, ValueError, OSError) as exc:
        soft_fail(str(exc))
        return

    ok = all(r["ok"] for r in results)
    if as_json:
        _out(results, True)
    else:
        for r in results:
            _print_unread(r.get("unread_notices") or [])
            for w in r["warnings"]:
                typer.secho(f"warning: {w['message']}", fg=typer.colors.YELLOW, err=True)
            for v in r["violations"]:
                typer.secho(f"VIOLATION: {v['message']}", fg=typer.colors.RED, err=True)
        typer.echo("AgentVCS verify: OK" if ok else "AgentVCS verify: BLOCKED (see violations above)")
    raise typer.Exit(0 if ok else 1)


@hooks_app.command("install")
def hooks_install(pre_commit: bool = typer.Option(False, "--pre-commit"),
                  force: bool = typer.Option(False, "--force")):
    """Install the pre-push hook (and optionally pre-commit)."""
    from cli import init as init_mod

    ws = load_workspace()
    for action in _call(init_mod.install_hooks, ws.root, pre_commit, force):
        typer.echo(f"- {action}")


@hooks_app.command("uninstall")
def hooks_uninstall():
    """Remove AgentVCS hooks."""
    from cli import init as init_mod

    ws = load_workspace()
    for action in _call(init_mod.uninstall_hooks, ws.root) or ["no AgentVCS hooks found"]:
        typer.echo(f"- {action}")


@config_app.command("push")
def config_push():
    """Push .avcs/config.yml policies to the server."""
    ws, client = _client()
    res = _call(client.put_policies, _policy_payload(ws.config))
    typer.echo(f"Synced policies for {res['project']}: require_claim={res['require_claim']}, "
               f"protected={res['protected']}, max_exclusive_paths={res['max_exclusive_paths']}")


@webhook_app.command("simulate")
def webhook_simulate(
    event: str = typer.Option(..., "--event", help="push | merge | delete"),
    branch: str = typer.Option(..., "--branch", help="Branch name"),
    secret: Optional[str] = typer.Option(None, "--secret", help="Defaults to AVCS_WEBHOOK_SECRET"),
    repo_url: Optional[str] = typer.Option(None, "--repo-url", help="Defaults to git origin URL"),
    pr_number: int = typer.Option(1, "--pr-number"),
):
    """Send a signed synthetic GitHub webhook to /webhooks/github for offline testing."""
    import httpx

    ws = load_workspace()
    if not ws.server_url:
        _fail("No server configured: run `avcs init` or set AVCS_SERVER_URL.")
    wh_secret = secret or os.environ.get("AVCS_WEBHOOK_SECRET", "")
    if not wh_secret:
        _fail("Webhook secret required (--secret or AVCS_WEBHOOK_SECRET).")
    origin = repo_url or git(ws.root, "remote", "get-url", "origin", check=False)
    if not origin:
        _fail("Repository URL required (--repo-url or git origin remote).")
    repo_meta = {"clone_url": origin, "html_url": origin}
    evt = event.strip().lower()
    if evt == "push":
        sha = git(ws.root, "rev-parse", "HEAD", check=False) or ("0" * 40)
        gh_event = "push"
        payload: dict[str, Any] = {"ref": f"refs/heads/{branch}", "after": sha, "deleted": False,
                                   "repository": repo_meta}
    elif evt == "merge":
        gh_event = "pull_request"
        payload = {"action": "closed", "pull_request": {"merged": True, "number": pr_number,
                                                        "head": {"ref": branch}}, "repository": repo_meta}
    elif evt == "delete":
        gh_event = "delete"
        payload = {"ref_type": "branch", "ref": branch, "repository": repo_meta}
    else:
        _fail("event must be one of: push, merge, delete")
        return
    body = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(wh_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    try:
        resp = httpx.post(f"{ws.server_url}/webhooks/github", content=body, timeout=15.0,
                          headers={"X-GitHub-Event": gh_event, "X-Hub-Signature-256": sig,
                                   "Content-Type": "application/json"})
    except httpx.TransportError as exc:
        _fail(f"AgentVCS server unreachable: {exc}")
        return
    if resp.status_code >= 400:
        _fail(f"Webhook failed ({resp.status_code}): {resp.text}")
    typer.echo(resp.text)


@app.command("bootstrap")
def bootstrap_cmd(
    db_path: Optional[Path] = typer.Option(None, "--db-path", help="Defaults to AVCS_DB_PATH or data/avcs.db"),
    project: str = typer.Option("demo", "--project"),
    repo_url: Optional[str] = typer.Option(None, "--repo-url"),
    default_branch: str = typer.Option("main", "--default-branch"),
):
    """Create demo humans (asha, ben, cara, admin) and a project in the local server DB."""
    from server.bootstrap import bootstrap_db

    target_db = db_path or Path(os.environ.get("AVCS_DB_PATH", "data/avcs.db"))
    tokens = bootstrap_db(target_db, project, repo_url, default_branch)
    typer.echo(f"Bootstrapped project {project!r} in {target_db}")
    for name, token in tokens.items():
        typer.echo(f"{name}: {token}")


if __name__ == "__main__":
    app()
