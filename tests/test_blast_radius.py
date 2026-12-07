"""Interface contracts: reference finding (ast + git grep) and notices to affected agents."""

from __future__ import annotations

import pytest

from server.analysis import blast_radius
from server.analysis.worker import AnalysisRunner
from server.gitmirror import GitMirror
from server.services import claim_service, contract_service, notice_service, project_service
from server.services.claim_service import ClaimInput


@pytest.fixture
def mirror_world(world, repos, tmp_path):
    project_service.upsert_project(world.ctx, world.project, repo_url=str(repos.origin))
    mirror = GitMirror(tmp_path / "mirrors")
    world.ctx.analysis = AnalysisRunner(world.ctx, mirror, raise_errors=True)
    mirror.sync(world.project, str(repos.origin), force=True)
    return world, repos, mirror


def test_symbol_name_parsing():
    assert blast_radius.symbol_name("app.auth.get_current_user(token) -> User") == "get_current_user"
    assert blast_radius.symbol_name("get_current_user") == "get_current_user"
    assert blast_radius.symbol_name("  User.save ") == "save"
    assert blast_radius.symbol_name("/tasks/{id}") is None


def test_python_usage_detection():
    assert blast_radius.python_uses_name("from a import f\nf()", "f")
    assert blast_radius.python_uses_name("import a\na.f()", "f")
    assert not blast_radius.python_uses_name("def f():\n    return 1\n", "f")
    assert not blast_radius.python_uses_name("x = 'f'\n", "f")  # strings are not references
    assert not blast_radius.python_uses_name("def broken(:\n", "f")


def test_find_references_symbol_path_route(mirror_world):
    world, repos, mirror = mirror_world
    ref = "refs/heads/main"
    files, method = blast_radius.find_references(mirror, world.project, ref, "app.auth.get_current_user", "signature")
    assert method == "ast+grep"
    assert files == ["app/tasks.py", "app/user.py", "docs/api.md"]
    files, method = blast_radius.find_references(mirror, world.project, ref, "app/models.py", "schema")
    assert method == "path" and files == ["app/auth.py"]
    files, method = blast_radius.find_references(mirror, world.project, ref, "app/auth.py", "other")
    assert files == ["app/tasks.py", "app/user.py"]
    files, method = blast_radius.find_references(mirror, world.project, ref, "GET /tasks/{task_id}", "route")
    assert method == "grep_fixed_route" and files == ["docs/api.md"]


def test_declare_notifies_dependent_agent_and_stores_graph(mirror_world):
    world, repos, mirror = mirror_world
    author, dependent = world.agent("asha", "codex"), world.agent("ben", "claude_code")
    claim_service.claim(world.ctx, author, ClaimInput(paths=["app/auth.py"], intent="Request-based auth",
                                                      branch="feat-auth"))
    claim_service.claim(world.ctx, dependent, ClaimInput(paths=["app/tasks.py"], intent="Pagination",
                                                         branch="feat-tasks"))
    contract = contract_service.declare(world.ctx, author, "app.auth.get_current_user", "signature",
                                        "get_current_user(token) -> User",
                                        "get_current_user(request) -> User | None")
    stored = contract_service.get(world.ctx, contract["id"])
    blast = stored["blast"]
    assert blast["files"] == ["app/tasks.py", "app/user.py", "docs/api.md"]
    assert [a["human"] for a in blast["agents"]] == ["ben"]
    assert blast["unclaimed_files"] == ["app/user.py", "docs/api.md"]
    assert blast["ref"] == "refs/heads/main"  # feat-auth is not pushed yet: default branch fallback
    assert "likely impact" in blast["note"].lower()
    notices = notice_service.inbox(world.ctx, dependent)
    assert len(notices) == 1 and notices[0]["kind"] == "contract_change"
    payload = notices[0]["payload"]
    assert payload["before"] == "get_current_user(token) -> User"
    assert payload["after"] == "get_current_user(request) -> User | None"
    assert payload["referencing_files"] == ["app/tasks.py"]
    assert payload["author_intent"] == "Request-based auth"
    assert notice_service.inbox(world.ctx, author) == []  # the author is not notified about itself
    assert {"contract.declared", "contract.affected", "notice.created"} <= set(world.event_types())


def test_contract_uses_pushed_branch_head(mirror_world):
    world, repos, mirror = mirror_world
    author = world.agent("asha")
    repos.branch("feat-auth", {"app/new_caller.py": "from app.auth import get_current_user\nget_current_user('t')\n"})
    claim_service.claim(world.ctx, author, ClaimInput(paths=["app/auth.py"], intent="x", branch="feat-auth"))
    k = contract_service.declare(world.ctx, author, "get_current_user", "signature", "a", "b")
    blast = contract_service.get(world.ctx, k["id"])["blast"]
    assert blast["ref"] == "refs/heads/feat-auth"
    assert "app/new_caller.py" in blast["files"]


def test_without_mirror_blast_reports_error_but_contract_is_kept(world):
    world.ctx.analysis = AnalysisRunner(world.ctx, GitMirror(world.storage.path.parent / "none"), raise_errors=True)
    a = world.agent("asha")
    k = contract_service.declare(world.ctx, a, "f", "signature", "a", "b")
    blast = contract_service.get(world.ctx, k["id"])["blast"]
    assert blast["error"] and blast["files"] == []
    assert k["status"] == "proposed"


def test_rename_with_old_symbol_and_new_symbol(mirror_world):
    world, repos, mirror = mirror_world
    author, dependent = world.agent("asha", "codex"), world.agent("ben", "claude_code")
    claim_service.claim(world.ctx, author, ClaimInput(paths=["app/auth.py"], intent="Rename auth", branch="feat-auth"))
    claim_service.claim(world.ctx, dependent, ClaimInput(paths=["app/tasks.py"], intent="Tasks", branch="feat-tasks"))
    contract = contract_service.declare(
        world.ctx, author, "get_current_user", "signature",
        "get_current_user(token)", "get_session_user(request)", new_symbol="get_session_user",
    )
    assert contract["new_symbol"] == "get_session_user"
    notices = notice_service.inbox(world.ctx, dependent)
    assert len(notices) == 1
    assert notices[0]["payload"]["old_symbol"] == "get_current_user"
    assert notices[0]["payload"]["new_symbol"] == "get_session_user"
    assert "get_session_user" in notices[0]["payload"]["summary"]


def test_implicit_python_shared_deps_attached_best_effort(mirror_world):
    world, repos, mirror = mirror_world
    a, b = world.agent("asha"), world.agent("ben")
    cid_a = claim_service.claim(world.ctx, a, ClaimInput(paths=["app/tasks.py"], intent="Tasks", branch="feat-a"))["claim_id"]
    cid_b = claim_service.claim(world.ctx, b, ClaimInput(paths=["app/auth.py"], intent="Auth", branch="feat-b"))["claim_id"]
    with world.storage.read() as uow:
        ca = uow.claims.get(cid_a)
        cb = uow.claims.get(cid_b)
    inferred_a = {p.path: p.mode for p in ca.paths}
    inferred_b = {p.path: p.mode for p in cb.paths}
    assert inferred_a == {"app/tasks.py": "exclusive", "app/auth.py": "inferred_shared"}
    assert inferred_b == {"app/auth.py": "exclusive", "app/models.py": "inferred_shared"}
