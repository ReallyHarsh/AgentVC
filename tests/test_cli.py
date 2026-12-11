"""`avcs` CLI against a live server and a real Git working tree."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from cli.main import app
from cli.workspace import expand_paths, WorkspaceError
from tests.fixtures.gitrepo import git

runner = CliRunner()


@pytest.fixture
def cli_env(world, live, repos, tmp_path, monkeypatch):
    world.human("asha")
    monkeypatch.chdir(repos.work)
    monkeypatch.setenv("AVCS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AVCS_TOKEN", raising=False)
    monkeypatch.setenv("AVCS_TOOL", "codex")
    for var in ("AVCS_SERVER_URL", "AVCS_PROJECT", "AVCS_BRANCH", "GITHUB_HEAD_REF", "AVCS_AGENT_LABEL"):
        monkeypatch.delenv(var, raising=False)
    git(repos.work, "checkout", "-q", "-b", "feat-auth")
    return world, live, repos


def run(*args, input=None):
    return runner.invoke(app, list(args), input=input, catch_exceptions=False)


def test_init_login_claim_check_release_status(cli_env, monkeypatch):
    world, live, repos = cli_env
    r = run("init", "--server", live.url, "--project", world.project, "--mcp", "claude_code,codex",
            "--ci-workflow")
    assert r.exit_code == 0, r.output
    workflow = (repos.work / ".github" / "workflows" / "agentvcs.yml").read_text(encoding="utf-8")
    assert f"project: {world.project}" in workflow and "fetch-depth: 0" in workflow
    assert (repos.work / ".avcs" / "config.yml").exists()
    assert ".avcs/session.json" in (repos.work / ".gitignore").read_text(encoding="utf-8")
    for f in ("AGENTS.md", "CLAUDE.md"):
        assert "AgentVCS protocol (mandatory)" in (repos.work / f).read_text(encoding="utf-8")
    assert json.loads((repos.work / ".mcp.json").read_text())["mcpServers"]["agentvcs"]["command"] == "avcs-mcp"
    assert "[mcp_servers.agentvcs]" in (repos.work / ".codex" / "config.toml").read_text()
    hook = repos.work / ".git" / "hooks" / "pre-push"
    assert "AgentVCS pre-push hook" in hook.read_text()
    # init is idempotent: the managed block is replaced, not duplicated
    run("init", "--server", live.url, "--project", world.project)
    assert (repos.work / "AGENTS.md").read_text(encoding="utf-8").count("avcs:begin") == 1

    r = run("login", "--token", "wrong-token-123")
    assert r.exit_code == 1 and "rejected" in r.output
    r = run("login", input=world.tokens["asha"] + "\n")
    assert r.exit_code == 0, r.output

    r = run("claim", "app/auth*.py", "-i", "Implement JWT auth", "--json")
    assert r.exit_code == 0, r.output
    result = json.loads(r.output)
    assert result["status"] == "granted"
    assert [p["path"] for p in result["paths"]] == ["app/auth.py"]
    assert (repos.work / ".avcs" / "session.json").exists()
    with world.storage.read() as uow:
        c = uow.claims.get(result["claim_id"])
        agent = uow.agents.get(c.agent_id)
    assert c.branch == "feat-auth" and c.base_sha and agent.tool == "codex"

    # a second human, other tool: contested, told who and why, exit code 3
    world.human("ben")
    monkeypatch.setenv("AVCS_TOKEN", world.tokens["ben"])
    monkeypatch.setenv("AVCS_TOOL", "claude_code")
    r = run("claim", "app/auth.py", "-i", "Refactor auth")
    assert r.exit_code == 3
    assert "asha (codex)" in r.output and "Implement JWT auth" in r.output
    r = run("check", "app/")
    assert "NOT allowed" in r.output
    r = run("claim", "app/", "-i", "everything")
    assert r.exit_code == 1  # broad top-level exclusive claim rejected by anti-squatting guardrail
    r = run("claim", "db/schema.sql", "-i", "migration")
    assert r.exit_code == 4

    world.human("root", admin=True)
    monkeypatch.setenv("AVCS_TOKEN", world.tokens["ben"])
    r = run("config", "push")
    assert r.exit_code != 0
    monkeypatch.setenv("AVCS_TOKEN", world.tokens["root"])
    r = run("config", "push")
    assert r.exit_code == 0 and "Synced policies" in r.output

    monkeypatch.delenv("AVCS_TOKEN")
    monkeypatch.setenv("AVCS_TOOL", "codex")
    r = run("status")
    assert "Implement JWT auth" in r.output and "db/schema.sql" in r.output
    r = run("release", result["claim_id"], "-s", "JWT done")
    assert r.exit_code == 0 and "done" in r.output


def test_expand_paths(repos):
    root = repos.work
    assert expand_paths(["app/"], root) == ["app/"]
    assert expand_paths(["app"], root) == ["app/"]  # existing folder becomes a prefix
    assert expand_paths(["app/*.py"], root) == ["app/__init__.py", "app/auth.py", "app/models.py",
                                                "app/tasks.py", "app/unrelated.py", "app/user.py"]
    assert expand_paths(["new/file.py"], root) == ["new/file.py"]  # not yet created is fine
    assert expand_paths(["auth.py"], root, root / "app") == ["app/auth.py"]
    with pytest.raises(WorkspaceError):
        expand_paths(["nomatch/*.zz"], root)
    with pytest.raises(WorkspaceError):
        expand_paths(["../outside.py"], root)


def test_missing_configuration_is_reported(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for var in ("AVCS_SERVER_URL", "AVCS_TOKEN", "AVCS_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AVCS_HOME", str(tmp_path / "home"))
    r = run("status")
    assert r.exit_code == 1 and "No server configured" in r.output


def test_webhook_simulate_and_bootstrap(cli_env, monkeypatch):
    world, live, repos = cli_env
    from server.services import project_service

    project_service.upsert_project(world.ctx, world.project, repo_url=str(repos.origin))
    run("init", "--server", live.url, "--project", world.project)
    run("login", "--token", world.tokens["asha"])
    cid = json.loads(run("claim", "app/auth.py", "-i", "auth", "--json").output)["claim_id"]

    monkeypatch.setenv("AVCS_WEBHOOK_SECRET", "test-secret")
    sim = run("webhook", "simulate", "--event", "merge", "--branch", "feat-auth")
    assert sim.exit_code == 0, sim.output
    with world.storage.read() as uow:
        assert uow.claims.get(cid).status == "done"

    boot_db = repos.work.parent / "boot.db"
    b = run("bootstrap", "--db-path", str(boot_db), "--project", "demo2")
    assert b.exit_code == 0 and "admin:" in b.output
