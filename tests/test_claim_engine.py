"""Claim engine rules (README section 6) and Phase 1 acceptance criteria."""

from __future__ import annotations

import pytest

from server.services import claim_service, lease_service, notice_service, project_service
from server.services.claim_service import ClaimInput
from server.services.common import BadRequest, Conflict, Forbidden, Invalid
from server.services.paths import InvalidPath, covers, normalize_path, overlaps


def claim(world, caller, paths, mode="exclusive", intent="work", branch="b", **kw):
    return claim_service.claim(world.ctx, caller, ClaimInput(paths=paths, intent=intent, mode=mode,
                                                             branch=branch, **kw))


# ---- path normalization and overlap ----------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("src/auth.py", "src/auth.py"),
    ("./src/auth.py", "src/auth.py"),
    ("src\\auth.py", "src/auth.py"),
    ("src//auth/", "src/auth/"),
    ("src/./auth.py", "src/auth.py"),
])
def test_normalize_ok(raw, expected):
    assert normalize_path(raw) == expected


@pytest.mark.parametrize("raw", ["/etc/passwd", "C:/x.py", "../x.py", "src/../../x", "", "  ",
                                 "src/*.py", "./", "a\x00b"])
def test_normalize_rejects(raw):
    with pytest.raises(InvalidPath):
        normalize_path(raw)


def test_overlap_rules():
    assert overlaps("src/a.py", "src/a.py")
    assert overlaps("src/", "src/a.py")
    assert overlaps("src/a.py", "src/")
    assert overlaps("src/", "src/sub/")
    assert not overlaps("src/a.py", "src/ab.py")
    assert not overlaps("src/a", "src/a.py")
    assert not overlaps("src/auth", "src/auth_utils.py")
    assert overlaps("src/auth/", "src/auth/jwt.py")
    assert not overlaps("src/", "srcx/a.py")
    assert covers("src/", "src/x/y.py") and not covers("src/a.py", "src/a.pyc")


# ---- overlap matrix --------------------------------------------------------------------

def test_exclusive_vs_exclusive_is_contested(world):
    a, b = world.agent("asha", "codex"), world.agent("ben", "claude_code")
    first = claim(world, a, ["src/auth.py"], intent="Implement JWT auth")
    assert first["status"] == "granted"
    second = claim(world, b, ["src/auth.py"])
    assert second["status"] == "contested"
    assert second["claim_id"] is not None
    assert second["attempt_id"] == second["claim_id"]
    conflict = second["conflicts"][0]
    assert conflict["path"] == "src/auth.py"
    assert conflict["held_by"] == {"agent": a.agent_id, "human": "asha", "tool": "codex", "label": None}
    assert conflict["intent"] == "Implement JWT auth"
    assert "asha" in second["suggestion"]
    # contested row is persisted with status='contested' and ignored by active overlap checks
    with world.storage.read() as uow:
        assert len(uow.claims.list(world.project, statuses=("active",))) == 1
        assert uow.claims.get(second["claim_id"]).status == "contested"
    assert "claim.contested" in world.event_types()


def test_exclusive_over_shared_warns_and_notifies(world):
    a, b = world.agent("asha"), world.agent("ben")
    assert claim(world, a, ["src/user.py"], mode="shared")["status"] == "granted"
    res = claim(world, b, ["src/user.py"], mode="exclusive")
    assert res["status"] == "granted_with_warnings"
    assert res["warnings"] == [{"kind": "shared_dependents", "path": "src/user.py", "agents": [a.agent_id]}]
    notices = notice_service.inbox(world.ctx, a)
    assert [n["kind"] for n in notices] == ["claim_overlap"]


def test_shared_over_exclusive_warns(world):
    a, b = world.agent("asha"), world.agent("ben")
    claim(world, a, ["src/user.py"])
    res = claim(world, b, ["src/user.py"], mode="shared")
    assert res["status"] == "granted_with_warnings"
    assert res["warnings"][0]["kind"] == "held_exclusive"


def test_shared_vs_shared_ok(world):
    a, b = world.agent("asha"), world.agent("ben")
    claim(world, a, ["src/user.py"], mode="shared")
    assert claim(world, b, ["src/user.py"], mode="shared")["status"] == "granted"


def test_directory_prefix_overlap_both_ways(world):
    a, b = world.agent("asha"), world.agent("ben")
    claim(world, a, ["src/auth/"])
    assert claim(world, b, ["src/auth/jwt.py"])["status"] == "contested"
    c = world.agent("cara")
    claim(world, c, ["lib/pkg/x.py"])
    assert claim(world, b, ["lib/pkg/"])["status"] == "contested"
    assert claim(world, b, ["lib/pkgx/y.py"])["status"] == "granted"


def test_idempotent_reclaim_merges(world):
    a = world.agent("asha")
    first = claim(world, a, ["src/a.py"])
    again = claim(world, a, ["src/a.py"])
    more = claim(world, a, ["src/b.py"])
    assert first["claim_id"] == again["claim_id"] == more["claim_id"]
    assert again["status"] == "granted"
    with world.storage.read() as uow:
        c = uow.claims.get(first["claim_id"])
    assert [p.path for p in c.paths] == ["src/a.py", "src/b.py"]


def test_reclaim_shared_never_downgrades_exclusive(world):
    a = world.agent("asha")
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    claim(world, a, ["src/a.py"], mode="shared")
    with world.storage.read() as uow:
        assert uow.claims.get(cid).paths[0].mode == "exclusive"


def test_same_agent_different_branch_gets_separate_claim(world):
    a = world.agent("asha")
    one = claim(world, a, ["src/a.py"], branch="x")
    two = claim(world, a, ["src/a.py"], branch="y")
    assert two["status"] == "granted" and one["claim_id"] != two["claim_id"]


def test_invalid_input_rejected(world):
    a = world.agent("asha")
    with pytest.raises(Invalid):
        claim(world, a, ["../etc/passwd"])
    with pytest.raises(Invalid):
        claim(world, a, ["src/a.py"], mode="weird")
    with pytest.raises(Invalid):
        claim(world, a, ["src/a.py"], intent=" ")
    with pytest.raises(Invalid):
        claim(world, a, [])


# ---- leases ----------------------------------------------------------------------------

def test_lease_expiry_marks_stale_and_stale_does_not_block(world):
    a, b = world.agent("asha"), world.agent("ben")
    old = claim(world, a, ["src/a.py"])["claim_id"]
    world.clock.advance(1801)
    res = claim(world, b, ["src/a.py"])
    assert res["status"] == "granted"
    with world.storage.read() as uow:
        assert uow.claims.get(old).status == "abandoned"
    types = world.event_types()
    assert "claim.stale" in types and "claim.abandoned" in types
    assert [n["kind"] for n in notice_service.inbox(world.ctx, a)] == ["claim_taken_over"]


def test_sweep_without_takeover_leaves_stale(world):
    a = world.agent("asha")
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    world.clock.advance(1801)
    with world.storage.write() as uow:
        assert lease_service.sweep(uow, world.project, world.ctx.now()) == [cid]
        assert uow.claims.get(cid).status == "stale"


def test_any_agent_call_renews_lease(world):
    a = world.agent("asha")
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    with world.storage.read() as uow:
        before = uow.claims.get(cid).lease_expires_at
    world.clock.advance(1000)
    from server.services import agent_service
    agent_service.resolve_agent(world.ctx, world.human("asha"), a.agent_id)  # any authenticated call
    with world.storage.read() as uow:
        after = uow.claims.get(cid).lease_expires_at
    assert after > before
    world.clock.advance(1000)  # 2000s after the claim but only 1000s after renewal
    b = world.agent("ben")
    assert claim(world, b, ["src/a.py"])["status"] == "contested"


def test_explicit_heartbeat(world):
    a = world.agent("asha")
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    world.clock.advance(100)
    res = lease_service.heartbeat(world.ctx, a, cid)
    assert res["ok"] and res["status"] == "active"
    other = world.agent("ben")
    with pytest.raises(Forbidden):
        lease_service.heartbeat(world.ctx, other, cid)


def test_own_stale_claim_revived_by_reclaim(world):
    a = world.agent("asha")
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    world.clock.advance(1801)
    res = claim(world, a, ["src/a.py"])
    assert res["claim_id"] == cid and res["status"] == "granted"


# ---- protected paths, release, force ---------------------------------------------------

def test_protected_needs_approval_then_admin_approves(world):
    a = world.agent("asha")
    admin = world.human("root", admin=True)
    res = claim(world, a, ["db/schema.sql"])
    assert res["status"] == "needs_approval" and res["claim_id"]
    assert claim(world, a, [".github/workflows/ci.yml"])["status"] == "needs_approval"
    assert claim(world, a, [".github/workflows/"])["status"] == "needs_approval"
    with pytest.raises(Forbidden):
        claim_service.approve(world.ctx, a, res["claim_id"])
    ok = claim_service.approve(world.ctx, admin, res["claim_id"])
    assert ok["status"] == "active"
    b = world.agent("ben")
    assert claim(world, b, ["db/schema.sql"])["status"] == "contested"
    types = world.event_types()
    assert "claim.approval_requested" in types and "claim.approved" in types


def test_pending_claim_does_not_block_and_approval_rechecks_conflicts(world):
    a, b = world.agent("asha"), world.agent("ben")
    admin = world.human("root", admin=True)
    pending = claim(world, a, ["db/schema.sql"])["claim_id"]
    # Ben's claim on the same protected file is also pending; approve Ben first.
    other = claim(world, b, ["db/schema.sql"])["claim_id"]
    claim_service.approve(world.ctx, admin, other)
    with pytest.raises(Conflict):
        claim_service.approve(world.ctx, admin, pending)
    with world.storage.read() as uow:
        assert uow.claims.get(pending).status == "contested"


def test_release_sets_done_with_summary_and_is_idempotent(world):
    a, b = world.agent("asha"), world.agent("ben")
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    with pytest.raises(Forbidden):
        claim_service.release(world.ctx, b, cid, "not mine")
    assert claim_service.release(world.ctx, a, cid, "Added JWT")["status"] == "done"
    assert claim_service.release(world.ctx, a, cid, "again")["already"] is True
    with world.storage.read() as uow:
        c = uow.claims.get(cid)
    assert c.status == "done" and c.summary == "Added JWT" and c.released_at
    assert claim(world, b, ["src/a.py"])["status"] == "granted"


def test_admin_release_of_others_claim_abandons_it(world):
    a = world.agent("asha")
    admin = world.human("root", admin=True)
    cid = claim(world, a, ["src/a.py"])["claim_id"]
    assert claim_service.release(world.ctx, admin, cid)["status"] == "abandoned"


def test_force_contested_attempt(world):
    a, b = world.agent("asha"), world.agent("ben")
    admin = world.human("root", admin=True)
    orig_id = claim(world, a, ["src/a.py"])["claim_id"]
    contested = claim(world, b, ["src/a.py"])
    with pytest.raises(Forbidden):
        claim_service.force(world.ctx, b, contested["claim_id"])
    forced = claim_service.force(world.ctx, admin, contested["claim_id"])
    assert forced["claim_id"] == contested["claim_id"]
    with world.storage.read() as uow:
        c = uow.claims.get(forced["claim_id"])
        orig = uow.claims.get(orig_id)
    assert c.forced_by == admin.human_id and c.status == "active"
    assert orig.status == "abandoned"
    assert claim_service.force(world.ctx, admin, contested["claim_id"])["already"] is True
    assert "claim.forced" in world.event_types()
    assert "claim.abandoned" in world.event_types()
    assert any(n["kind"] == "claim_taken_over" for n in notice_service.inbox(world.ctx, a))


def test_claim_on_default_branch_or_empty_rejected(world):
    a = world.agent("asha")
    for bad_branch in ("main", "", None):
        with pytest.raises(BadRequest) as exc_info:
            claim(world, a, ["src/a.py"], branch=bad_branch)
        assert exc_info.value.status_code == 400
        assert "feature branch" in exc_info.value.details["suggestion"]


def test_anti_squatting_rejects_broad_exclusive_claims(world):
    a = world.agent("asha")
    with pytest.raises(BadRequest) as exc_info:
        claim(world, a, ["src/"])
    assert exc_info.value.status_code == 400
    assert "narrower" in exc_info.value.details["suggestion"]
    # Shared claims on top-level directories are still permitted.
    assert claim(world, a, ["src/"], mode="shared")["status"] == "granted"
    # More than max_exclusive_files (25) is rejected.
    many = [f"src/f{i}.py" for i in range(26)]
    with pytest.raises(BadRequest):
        claim(world, a, many)


def test_pathspec_protected_matching_and_parent_dir(world):
    project_service.update_policies(world.ctx, world.project, {
        "protected": ["*.lock", ".github/workflows/*.yml"],
        "disallow_top_level_dir_exclusive": False,
    })
    a = world.agent("asha")
    assert claim(world, a, ["uv.lock"])["status"] == "needs_approval"
    assert claim(world, a, [".github/workflows/ci.yml"])["status"] == "needs_approval"
    assert claim(world, a, [".github/"])["status"] == "needs_approval"


def test_force_is_refused_on_protected_paths(world):
    a, b = world.agent("asha"), world.agent("ben")
    admin = world.human("root", admin=True)
    pending = claim(world, a, ["db/schema.sql"])
    claim_service.approve(world.ctx, admin, pending["claim_id"])
    contested = claim(world, b, ["db/schema.sql"])
    assert contested["status"] == "contested"
    with pytest.raises(Forbidden):
        claim_service.force(world.ctx, admin, contested["attempt_id"])
    assert "claim.forced" not in world.event_types()


@pytest.mark.parametrize("lease", [0, 29, 7 * 24 * 3600 + 1])
def test_lease_seconds_out_of_range_rejected(world, lease):
    with pytest.raises(Invalid):
        claim(world, world.agent("asha"), ["src/a.py"], lease_seconds=lease)


def test_check_reports_holders_and_protected(world):
    a, b = world.agent("asha"), world.agent("ben")
    claim(world, a, ["src/a.py"])
    claim(world, a, ["src/s.py"], mode="shared")
    res = claim_service.check(world.ctx, b, ["src/a.py", "src/s.py", "package-lock.json"])
    assert res["allowed"] is False
    assert {h["path"] for h in res["held_by"]} == {"src/a.py", "src/s.py"}
    assert res["protected"] == ["package-lock.json"]
    assert claim_service.check(world.ctx, b, ["src/s.py"])["allowed"] is True
    assert claim_service.check(world.ctx, a, ["src/a.py"])["allowed"] is True


# ---- event log -------------------------------------------------------------------------

def test_events_are_sequenced_and_replay_in_order(world):
    a, b = world.agent("asha"), world.agent("ben")
    claim(world, a, ["src/a.py"])
    claim(world, b, ["src/a.py"])
    claim_service.release(world.ctx, a, claim(world, a, ["src/a.py"])["claim_id"], "done")
    events = world.events()
    seqs = [e.seq for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    tail = world.events(since=seqs[2])
    assert [e.seq for e in tail] == seqs[3:]
    assert "claim.created" in [e.type for e in events]
