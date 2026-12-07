"""Merge forecast, claim-honesty score and situational briefs (Phase 5)."""

from __future__ import annotations

import pytest

from server.analysis import forecast, honesty
from server.gitmirror import GitMirror, git_version, MIN_MERGE_TREE_VERSION
from server.services import claim_service, contract_service, ledger_service, project_service
from server.services.claim_service import ClaimInput

pytestmark = pytest.mark.skipif(git_version() < MIN_MERGE_TREE_VERSION, reason="git too old for merge-tree")


@pytest.fixture
def setup(world, repos, tmp_path):
    project_service.upsert_project(world.ctx, world.project, repo_url=str(repos.origin))
    mirror = GitMirror(tmp_path / "mirrors")
    return world, repos, mirror


def sync(world, repos, mirror):
    mirror.sync(world.project, str(repos.origin), force=True)


def test_predict_results(setup):
    world, repos, mirror = setup
    repos.branch("a", {"app/auth.py": "def get_current_user(request):\n    return 1\n"})
    repos.branch("b", {"app/auth.py": "def get_current_user(token, extra):\n    return 2\n"})
    repos.branch("c", {"app/tasks.py": "x = 1\n"})
    repos.branch("d", {"app/auth.py": "from app.models import User\n\n\ndef get_current_user(token):\n"
                                      "    return User(token)\n\n\ndef added_at_end():\n    return 3\n"})
    sync(world, repos, mirror)
    assert forecast.predict(mirror, world.project, "a", "b") == ("conflict", ["app/auth.py"])
    assert forecast.predict(mirror, world.project, "a", "c") == ("clean", [])
    assert forecast.predict(mirror, world.project, "c", "d") == ("clean", [])
    repos.branch("e", {"app/auth.py": "# header comment\nfrom app.models import User\n\n\n"
                                      "def get_current_user(token):\n    return User(token)\n"})
    sync(world, repos, mirror)
    assert forecast.predict(mirror, world.project, "d", "e") == ("same_file_clean", ["app/auth.py"])
    assert forecast.predict(mirror, world.project, "a", "not-pushed") == ("unknown", [])


def test_update_only_active_pushed_branches_and_emits_on_change(setup):
    world, repos, mirror = setup
    a, b, c = world.agent("asha"), world.agent("ben"), world.agent("cara")
    for caller, branch in ((a, "a"), (b, "b"), (c, "local-only")):
        claim_service.claim(world.ctx, caller, ClaimInput(paths=[f"{branch}.txt"], intent="i", branch=branch))
    repos.branch("a", {"app/auth.py": "one\n"})
    repos.branch("b", {"app/auth.py": "two\n"})
    repos.branch("stale-branch", {"x": "y"})
    sync(world, repos, mirror)
    out = forecast.update(world.ctx, mirror, world.project)
    assert out == [{"branch_a": "a", "branch_b": "b", "result": "conflict", "files": ["app/auth.py"]}]
    assert world.event_types().count("forecast.updated") == 1
    forecast.update(world.ctx, mirror, world.project)  # unchanged result: no new event
    assert world.event_types().count("forecast.updated") == 1
    matrix = forecast.matrix(world.ctx, world.project)
    assert matrix["branches"] == ["a", "b", "local-only"] and "pushed" in matrix["note"]
    assert forecast.update(world.ctx, mirror, world.project, changed_branch="zzz") == []
    throttle = forecast.Throttle(60)
    assert len(forecast.update(world.ctx, mirror, world.project, throttle=throttle)) == 1
    assert forecast.update(world.ctx, mirror, world.project, throttle=throttle) == []


def test_honesty_score_changes_when_editing_unclaimed_file(setup):
    world, repos, mirror = setup
    a = world.agent("asha")
    cid = claim_service.claim(world.ctx, a, ClaimInput(paths=["app/auth.py"], intent="i", branch="feat"))["claim_id"]
    repos.branch("feat", {"app/auth.py": "changed\n"})
    sync(world, repos, mirror)
    first = honesty.score_claim(world.ctx, mirror, world.project, cid)
    assert first["precision"] == 1.0 and first["undeclared"] == []
    repos.branch("feat", {"app/auth.py": "changed\n", "app/models.py": "sneaky\n"})
    sync(world, repos, mirror)
    second = honesty.score_claim(world.ctx, mirror, world.project, cid)
    assert second["precision"] == 0.5 and second["undeclared"] == ["app/models.py"]
    assert second["agent_score"] == 0.5
    assert "drift.detected" in world.event_types()


def test_honesty_score_math():
    assert honesty.score(["src/"], []) == (1.0, [])
    assert honesty.score(["src/"], ["src/a.py", "src/b.py"]) == (1.0, [])
    assert honesty.score(["src/a.py"], ["src/a.py", "lib/x.py", "lib/y.py", "src/b.py"]) == (
        0.25, ["lib/x.py", "lib/y.py", "src/b.py"])


def test_brief_is_rule_based_and_relevant(world):
    a, b = world.agent("asha", "codex"), world.agent("ben", "claude_code")
    claim_service.claim(world.ctx, a, ClaimInput(paths=["app/auth.py"], intent="JWT", branch="x"))
    claim_service.claim(world.ctx, a, ClaimInput(paths=["app/models.py"], intent="JWT", branch="x"))
    ledger_service.log_decision(world.ctx, a, world.project, "Tokens are JWT")
    contract_service.declare(world.ctx, a, "app/auth.py", "signature", "f(token)", "f(request)")
    text = ledger_service.get_brief(world.ctx, b, world.project, "touch auth", ["app/auth.py", "db/schema.sql"])
    assert "Do not edit" in text and "asha (codex)" in text and "JWT" in text
    assert "Protected paths" in text and "db/schema.sql" in text
    assert "Recent interface contracts" in text and "f(token) -> f(request)" in text
    assert "Tokens are JWT" in text
    quiet = ledger_service.get_brief(world.ctx, b, world.project, "", ["lib/other.py"])
    assert "Overlapping claims: none" in quiet


def test_honesty_after_merging_main_uses_three_dot_diff(setup):
    from tests.fixtures.gitrepo import commit_all, git, write

    world, repos, mirror = setup
    a = world.agent("asha")
    base_sha = git(repos.work, "rev-parse", "HEAD")
    cid = claim_service.claim(
        world.ctx, a, ClaimInput(paths=["app/tasks.py"], intent="Tasks", branch="feat-rebase", base_sha=base_sha)
    )["claim_id"]

    # Advance main with an unrelated file and merge main into feat-rebase.
    git(repos.work, "checkout", "-q", "main")
    write(repos.work, "app/unrelated.py", "# changed on main\n")
    commit_all(repos.work, "main advance")
    git(repos.work, "push", "-q", "origin", "main")

    git(repos.work, "checkout", "-q", "-b", "feat-rebase", base_sha)
    git(repos.work, "merge", "-q", "--no-edit", "main")
    write(repos.work, "app/tasks.py", "# ben task change\n")
    commit_all(repos.work, "feat edit")
    git(repos.work, "push", "-q", "origin", "feat-rebase")

    sync(world, repos, mirror)
    res = honesty.score_claim(world.ctx, mirror, world.project, cid)
    assert res["precision"] == 1.0
    assert res["undeclared"] == []
    assert res["touched"] == ["app/tasks.py"]
