"""The scripted demo scenario end to end (also covers Phase 5: forecast and honesty)."""

from __future__ import annotations

from demo import scripted_agents
from server.services import project_service

SECRET = "test-secret"


def test_baseline_without_avcs_breaks(tmp_path):
    result = scripted_agents.scenario_without_avcs(tmp_path / "base", narrate=lambda _: None)
    assert result["merge_conflicts"] == 1
    assert result["tests_green"] is False


def test_scenario_with_avcs(world, live, tmp_path):
    workdir = tmp_path / "with"
    project_service.upsert_project(world.ctx, world.project, repo_url=str(workdir / "origin.git"))
    tokens = {}
    for name, _ in scripted_agents.AGENTS:
        world.human(name)
        tokens[name] = world.tokens[name]
    lines: list[str] = []
    result = scripted_agents.scenario_with_avcs(workdir, live.url, tokens, world.project, SECRET,
                                                narrate=lines.append)
    assert result["collisions_prevented"] == 1
    assert result["notices_delivered"] == 1
    assert result["verify_blocks"] == 1 and result["ci_blocked_cara"]
    assert result["merge_conflicts"] == 0 and result["tests_green"] is True
    pairs = {(p["branch_a"], p["branch_b"]): p["result"] for p in result["forecast"]}
    assert pairs[("asha-work", "cara-work")] == "conflict"
    assert pairs[("asha-work", "ben-work")] == "clean"
    # Ben edited models.py without claiming it; Cara edited auth.py without a claim.
    assert result["honesty"]["ben"] < 1.0 and result["honesty"]["cara"] < 1.0
    assert result["honesty"]["asha"] == 1.0
    types = world.event_types()
    for t in ("claim.contested", "contract.affected", "verify.failed", "forecast.updated", "drift.detected",
              "webhook.merge", "contract.merged", "claim.released"):
        assert t in types, t
    with world.storage.read() as uow:
        cara = [c for c in uow.claims.list(world.project) if c.branch == "cara-work"]
    assert cara and all(c.status == "abandoned" for c in cara)  # branch deleted
