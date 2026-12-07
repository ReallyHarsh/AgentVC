"""GitHub webhook: HMAC verification and merge/delete/push reconciliation."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from server.main import create_app
from server.services import claim_service, contract_service, project_service
from server.services.claim_service import ClaimInput
from server.services.webhook_service import _repo_key

SECRET = "s3cret"


@pytest.fixture
def hook_api(world, repos, tmp_path):
    world.ctx.settings = replace(world.ctx.settings, webhook_secret=SECRET, mirror_dir=tmp_path / "mirrors")
    project_service.upsert_project(world.ctx, world.project, repo_url=str(repos.origin))
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        yield client


def send(client, event, payload, secret=SECRET, sign=True):
    body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "Content-Type": "application/json"}
    if sign:
        headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/github", content=body, headers=headers)


def repo(repos):
    return {"clone_url": str(repos.origin), "full_name": "x/origin"}


def test_rejects_unsigned_and_bad_signatures(hook_api, repos):
    assert send(hook_api, "ping", {"repository": repo(repos)}, sign=False).status_code == 401
    assert send(hook_api, "ping", {"repository": repo(repos)}, secret="wrong").status_code == 401
    assert send(hook_api, "ping", {"repository": repo(repos)}).status_code == 200


def test_missing_secret_rejects_everything(world):
    app = create_app(ctx=world.ctx, inline_analysis=True)
    with TestClient(app) as client:
        assert send(client, "ping", {}).status_code == 503


def test_merge_releases_claims_and_merges_contracts(hook_api, world, repos):
    a = world.agent("asha")
    cid = claim_service.claim(world.ctx, a, ClaimInput(paths=["app/auth.py"], intent="i", branch="feat-a"))["claim_id"]
    k = contract_service.declare(world.ctx, a, "app.auth.get_current_user", "signature", "(token)", "(request)")
    repos.branch("feat-a", {"app/auth.py": "def get_current_user(request):\n    return None\n"})
    r = send(hook_api, "push", {"ref": "refs/heads/feat-a", "after": "abc", "repository": repo(repos)})
    assert r.status_code == 200 and r.json()["committed"] == [k["id"]]
    r = send(hook_api, "pull_request", {"action": "closed", "repository": repo(repos),
                                        "pull_request": {"merged": True, "number": 7, "head": {"ref": "feat-a"}}})
    assert r.json()["released"] == [cid] and r.json()["merged"] == [k["id"]]
    with world.storage.read() as uow:
        assert uow.claims.get(cid).status == "done"
        assert uow.contracts.get(k["id"]).status == "merged"
    types = world.event_types()
    assert {"webhook.push", "webhook.merge", "contract.committed", "contract.merged", "claim.released"} <= set(types)


def test_closed_unmerged_pr_changes_nothing(hook_api, world, repos):
    a = world.agent("asha")
    cid = claim_service.claim(world.ctx, a, ClaimInput(paths=["x.py"], intent="i", branch="feat-a"))["claim_id"]
    send(hook_api, "pull_request", {"action": "closed", "repository": repo(repos),
                                    "pull_request": {"merged": False, "head": {"ref": "feat-a"}}})
    with world.storage.read() as uow:
        assert uow.claims.get(cid).status == "active"


def test_branch_delete_abandons_claims(hook_api, world, repos):
    a = world.agent("asha")
    cid = claim_service.claim(world.ctx, a, ClaimInput(paths=["x.py"], intent="i", branch="feat-z"))["claim_id"]
    r = send(hook_api, "delete", {"ref_type": "branch", "ref": "feat-z", "repository": repo(repos)})
    assert r.json()["abandoned"] == [cid]
    with world.storage.read() as uow:
        assert uow.claims.get(cid).status == "abandoned"


def test_unknown_repository_is_ignored(hook_api, world):
    r = send(hook_api, "push", {"ref": "refs/heads/x", "repository": {"clone_url": "https://github.com/a/b.git"}})
    assert r.status_code == 200 and r.json()["projects"] == []


@pytest.mark.parametrize("a, b", [
    ("https://github.com/Org/Repo.git", "git@github.com:org/repo.git"),
    ("https://github.com/org/repo", "ssh://git@github.com/org/repo.git"),
    ("https://user@github.com/org/repo.git", "https://github.com/org/repo"),
])
def test_repo_url_matching(a, b):
    assert _repo_key(a) == _repo_key(b)


def test_oversized_body_rejected_before_parsing(hook_api):
    r = hook_api.post("/webhooks/github", content=b"x" * (5 * 1024 * 1024 + 1),
                      headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=00"})
    assert r.status_code == 413


def test_merged_pr_from_fork_with_same_branch_name_changes_nothing(hook_api, world, repos):
    a = world.agent("asha")
    cid = claim_service.claim(world.ctx, a, ClaimInput(paths=["x.py"], intent="i", branch="feat-a"))["claim_id"]
    for head_repo in ({"id": 99, "full_name": "stranger/origin"}, None):
        r = send(hook_api, "pull_request", {
            "action": "closed", "repository": {**repo(repos), "id": 1},
            "pull_request": {"merged": True, "number": 8, "head": {"ref": "feat-a", "repo": head_repo}}})
        assert r.status_code == 200 and "released" not in r.json()
    with world.storage.read() as uow:
        assert uow.claims.get(cid).status == "active"
    r = send(hook_api, "pull_request", {
        "action": "closed", "repository": {**repo(repos), "id": 1},
        "pull_request": {"merged": True, "number": 9, "head": {"ref": "feat-a", "repo": {"id": 1}}}})
    assert r.json()["released"] == [cid]
