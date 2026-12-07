"""Enforcement: verify rules, the local pre-push hook, CI mode and server-down behavior."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from server.services import claim_service, verify_service
from server.services.claim_service import ClaimInput
from tests.fixtures.gitrepo import GIT_ENV_ARGS, commit_all, git, write


def claim(world, caller, paths, branch, mode="exclusive", intent="work"):
    return claim_service.claim(world.ctx, caller, ClaimInput(paths=paths, intent=intent, mode=mode, branch=branch))


# ---- verify rules (service level) ------------------------------------------------------

def test_verify_rules(world):
    a, b = world.agent("asha", "codex"), world.agent("ben", "claude_code")
    claim(world, a, ["app/auth.py"], "feat-a", intent="JWT auth")
    claim(world, b, ["app/tasks.py"], "feat-b")
    res = verify_service.verify(world.ctx, b, world.project, "feat-b",
                                ["app/tasks.py", "app/auth.py", "README.md", "db/schema.sql"])
    assert not res["ok"]
    kinds = {v["file"]: v["kind"] for v in res["violations"]}
    assert kinds == {"app/auth.py": "held_by_other", "db/schema.sql": "protected_unapproved"}
    held = next(v for v in res["violations"] if v["file"] == "app/auth.py")
    assert "asha (codex)" in held["message"] and "JWT auth" in held["message"]
    assert [w["file"] for w in res["warnings"]] == ["README.md"]
    ok = verify_service.verify(world.ctx, b, world.project, "feat-b", ["app/tasks.py"])
    assert ok["ok"] and ok["claimants"][0]["human"] == "ben"
    assert "verify.failed" in world.event_types() and "verify.passed" in world.event_types()


def test_verify_require_claim_and_protected_approval(tmp_path):
    from tests.conftest import World

    world = World(tmp_path, protected=["db/schema.sql"], require_claim=True)
    a = world.agent("asha")
    admin = world.human("root", admin=True)
    res = verify_service.verify(world.ctx, a, world.project, "feat", ["notes.txt"])
    assert not res["ok"] and res["violations"][0]["kind"] == "undeclared_edit"
    pending = claim(world, a, ["db/schema.sql"], "feat")["claim_id"]
    assert not verify_service.verify(world.ctx, a, world.project, "feat", ["db/schema.sql"])["ok"]
    claim_service.approve(world.ctx, admin, pending)
    assert verify_service.verify(world.ctx, a, world.project, "feat", ["db/schema.sql"])["ok"]


def test_verify_shared_claim_does_not_block_and_stale_own_claim_warns(world):
    a, b = world.agent("asha"), world.agent("ben")
    claim(world, a, ["app/user.py"], "feat-a", mode="shared")
    claim(world, b, ["app/x.py"], "feat-b")
    res = verify_service.verify(world.ctx, b, world.project, "feat-b", ["app/user.py"])
    assert res["ok"] and res["warnings"][0]["kind"] == "undeclared_edit"
    world.clock.advance(1801)
    res = verify_service.verify(world.ctx, b, world.project, "feat-b", ["app/x.py"])
    assert res["ok"] and res["warnings"][0]["kind"] == "stale_claim"


# ---- local hook and CI (real git, real CLI subprocess) ---------------------------------

def _env(live_url: str, token: str, project: str, home: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AVCS_", "GITHUB_"))}
    env.update({"AVCS_SERVER_URL": live_url, "AVCS_TOKEN": token, "AVCS_PROJECT": project,
                "AVCS_HOME": str(home)})
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    return env


def _avcs(args, cwd, env, stdin=None):
    return subprocess.run([str(Path(sys.executable).parent / "avcs"), *args], cwd=cwd, env=env,
                          capture_output=True, text=True, input=stdin, timeout=60)


@pytest.fixture
def hook_setup(world, live, repos, tmp_path):
    a = world.agent("asha", "codex", label="feat-a")
    world.human("ben")
    claim(world, a, ["app/auth.py"], "feat-a", intent="JWT auth")
    ben_repo = repos.clone("ben")
    env = _env(live.url, world.tokens["ben"], world.project, tmp_path / "home")
    r = _avcs(["init", "--server", live.url, "--project", world.project], ben_repo, env)
    assert r.returncode == 0, r.stderr + r.stdout
    git(ben_repo, "checkout", "-q", "-b", "feat-b")
    r = _avcs(["claim", "app/tasks.py", "-i", "Paginate tasks"], ben_repo, env)
    assert r.returncode == 0, r.stderr + r.stdout
    return world, live, repos, ben_repo, env


def test_pre_push_hook_blocks_edit_of_others_exclusive_claim(hook_setup):
    world, live, repos, ben_repo, env = hook_setup
    write(ben_repo, "app/tasks.py", "# paginated\n")
    commit_all(ben_repo, "paginate")
    push = subprocess.run(["git", "push", "-q", "origin", "feat-b"], cwd=ben_repo, env=env,
                          capture_output=True, text=True, timeout=60)
    assert push.returncode == 0, push.stderr  # own claim: allowed

    write(ben_repo, "app/auth.py", "# sneaky edit\n")
    commit_all(ben_repo, "touch auth")
    push = subprocess.run(["git", "push", "-q", "origin", "feat-b"], cwd=ben_repo, env=env,
                          capture_output=True, text=True, timeout=60)
    assert push.returncode != 0
    assert "VIOLATION" in push.stderr and "asha (codex)" in push.stderr
    assert "verify.failed" in world.event_types()


def test_ci_mode_blocks_with_holder_named(hook_setup):
    world, live, repos, ben_repo, env = hook_setup
    base = git(ben_repo, "rev-parse", "HEAD")
    write(ben_repo, "app/auth.py", "# sneaky edit\n")
    head = commit_all(ben_repo, "touch auth")
    r = _avcs(["verify", "--ci", "--base", base, "--head", head, "--branch", "feat-b"], ben_repo, env)
    assert r.returncode == 1
    assert "asha (codex)" in r.stderr
    r = _avcs(["verify", "--ci", "--base", base, "--head", base, "--branch", "feat-b"], ben_repo, env)
    assert r.returncode == 0


def test_server_down_local_warns_ci_fails(hook_setup):
    world, live, repos, ben_repo, env = hook_setup
    write(ben_repo, "app/auth.py", "# sneaky edit\n")
    head = commit_all(ben_repo, "touch auth")
    down = dict(env, AVCS_SERVER_URL="http://127.0.0.1:9")  # nothing listens on the discard port
    push = subprocess.run(["git", "push", "-q", "origin", "feat-b"], cwd=ben_repo, env=down,
                          capture_output=True, text=True, timeout=60)
    assert push.returncode == 0, push.stderr
    assert "unreachable" in push.stderr.lower()
    r = _avcs(["verify", "--ci", "--base", f"{head}~1", "--head", head, "--branch", "feat-b"], ben_repo, down)
    assert r.returncode == 1 and "unreachable" in r.stderr.lower()


def test_pre_commit_hook_checks_staged_files_and_uninstall(hook_setup):
    world, live, repos, ben_repo, env = hook_setup
    r = _avcs(["hooks", "install", "--pre-commit"], ben_repo, env)
    assert r.returncode == 0 and "pre-commit" in r.stdout, r.stdout + r.stderr
    write(ben_repo, "app/auth.py", "# sneaky edit\n")
    git(ben_repo, "add", "-A")
    blocked = subprocess.run(["git", *GIT_ENV_ARGS, "commit", "-q", "-m", "touch auth"], cwd=ben_repo, env=env,
                             capture_output=True, text=True, timeout=60)
    assert blocked.returncode != 0 and "asha (codex)" in blocked.stderr
    r = _avcs(["hooks", "uninstall"], ben_repo, env)
    assert r.returncode == 0
    hooks = Path(git(ben_repo, "rev-parse", "--git-path", "hooks"))
    hooks = hooks if hooks.is_absolute() else ben_repo / hooks
    assert not (hooks / "pre-commit").exists() and not (hooks / "pre-push").exists()
    allowed = subprocess.run(["git", *GIT_ENV_ARGS, "commit", "-q", "-m", "touch auth"], cwd=ben_repo, env=env,
                             capture_output=True, text=True, timeout=60)
    assert allowed.returncode == 0, allowed.stderr


def test_hook_is_fast(hook_setup):
    import time

    world, live, repos, ben_repo, env = hook_setup
    write(ben_repo, "app/tasks.py", "# faster\n")
    commit_all(ben_repo, "tasks")
    start = time.perf_counter()
    push = subprocess.run(["git", "push", "-q", "origin", "feat-b"], cwd=ben_repo, env=env,
                          capture_output=True, text=True, timeout=60)
    elapsed = time.perf_counter() - start
    assert push.returncode == 0, push.stderr
    assert elapsed < 4.0, elapsed  # includes git push itself and Python start-up on Windows


def test_rebase_or_merge_main_does_not_trigger_violation(hook_setup):
    world, live, repos, ben_repo, env = hook_setup
    # Teammate pushes an edit to app/auth.py (claimed by asha) onto main.
    other = repos.clone("teammate")
    write(other, "app/auth.py", "# main update by teammate\n")
    commit_all(other, "teammate main commit")
    git(other, "push", "-q", "origin", "main")

    # Ben merges origin/main into feat-b and edits only his own claimed file.
    git(ben_repo, "fetch", "-q", "origin")
    git(ben_repo, "merge", "-q", "--no-edit", "origin/main")
    write(ben_repo, "app/tasks.py", "# ben feature\n")
    commit_all(ben_repo, "ben edit")
    push = subprocess.run(["git", "push", "-q", "origin", "feat-b"], cwd=ben_repo, env=env,
                          capture_output=True, text=True, timeout=60)
    assert push.returncode == 0, push.stderr


def test_verify_prints_unread_notices_banner(hook_setup):
    from server.services import notice_service

    world, live, repos, ben_repo, env = hook_setup
    with world.storage.write() as uow:
        ben_agents = [a for a in uow.agents.list(world.project) if a.human_name == "ben"]
        assert ben_agents
        notice_service.create(uow, world.ctx.now(), world.project, ben_agents[0].id,
                              "contract_change", "get_current_user signature changed", {})
    write(ben_repo, "app/tasks.py", "# triggers pre-push verify\n")
    commit_all(ben_repo, "tasks edit")
    push = subprocess.run(["git", "push", "-q", "origin", "feat-b"], cwd=ben_repo, env=env,
                          capture_output=True, text=True, timeout=60)
    assert push.returncode == 0, push.stderr
    assert "unread notice" in push.stderr.lower()
    assert "get_current_user signature changed" in push.stderr
