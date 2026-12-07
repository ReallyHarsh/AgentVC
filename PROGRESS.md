# Progress

As of 2026-12-07. All of this is uncommitted on `feature/soham-contribution`.

**Rule used in this file:** "Verified" means it was actually run, either by an automated test or by
hand, and the method is named. Anything else is listed under "Unverified" or "Not done".

## Latest verification run

| Check | Result |
|---|---|
| `python -m pytest` (12 test files) | **105 passed** in 192 s (Windows 11, Python 3.13.5, Git 2.51.0) |
| `demo/sample_app` tests | 3 passed |
| `compileall` and an unused-import scan | Clean |
| Real `avcs-server` process | `/healthz` 200, unauthenticated `/ledger` 401, unsigned webhook 401, `/` redirects to login. Checked before the review changes. |
| Wheel built and installed in a clean venv | Server, static files, MCP import and `avcs init` all work. Checked before the review changes; none of those changes touch packaging. |
| Dashboard in a real browser | Live updates, blast graph, forecast matrix, honesty cards, replay, reconnect, and Force with the CSRF header. A POST without the header gets 403. |
| Benchmark (`bench/run_benchmark.py --runs 3`) | Recorded in `bench/results/benchmark-20261207T162600Z.*`. Run before the review changes. |

## Completed and verified

**Phase 1:**
- All §6 overlap rules.
- Idempotent re-claim, stale takeover, protected approval, lease expiry, sweeps and ordered replay.
- Concurrency: exactly one claim granted out of 40 threads, and out of 8 processes.

**Phase 2:**
- Agent sessions and `avcs init`.
- `avcs-mcp` over real stdio with two identities: claim → contested, naming the holder → release.

**Phase 3:**
- A real git pre-push hook blocks with the holder named.
- The pre-commit hook (`--staged`) and hooks uninstall work.
- `verify --ci` blocks.
- Server down: a warning locally, a failure in CI.
- Signed webhooks: a merge releases claims and a delete abandons them. Unsigned requests get 401, a missing secret 503, oversized bodies 413, and fork PRs are ignored.

**Phase 4:**
- Contract → blast radius → notice to the dependent agent, plus the graph.
- SSE live updates, with resume through `Last-Event-ID`.
- Dashboard login: HttpOnly, SameSite=Strict cookie plus the CSRF header.

**Phase 5:**
- Forecast with a deliberate conflict.
- The honesty score drops on an unclaimed edit.
- Replay (checked in the browser).
- The brief.

**Phase 6:**
- The scripted scenario end to end (test, plus three benchmark runs).
- Benchmark results recorded, with limitations.
- Runbook, scenario and decision docs.

**Admin:** `avcs-admin` humans, tokens and projects (tests).

## Unverified (implemented, never run for real)

| Item | Why it is unverified | How to verify |
|---|---|---|
| Real agent tools (Claude Code, Codex, OpenCode, Antigravity) via MCP | None installed | `docs/tool_integration.md`, final section |
| GitHub Action (`action/action.yml`) on a real PR | It references `ReallyHarsh/AgentVC/action@main`, which does not exist until this work is on `main` | Merge, add the workflow to a test repo, open a PR that edits another agent's file |
| Real GitHub webhooks | No public server URL | Point a test repo's webhook at a reachable server |
| Docker image and compose | Docker is not installed (not on Windows, not in WSL) | `docker compose up -d --build`, then `/healthz` |
| Python 3.12 | Only 3.13.5 is available | Run the suite on 3.12 (the Docker image uses 3.12) |
| Linux / macOS | Only Windows was tested. WSL has no `pip` or `venv` | Run the suite on Linux |
| Private repository mirror | No credentials configured | A deploy key plus an SSH `repo_url` |
| OpenCode project config file name (`opencode.json`) | The docs do not confirm it | Start OpenCode in a repo after `avcs init --mcp opencode` |

## Not done

- **§14 Phase 2 acceptance:** "Two real agents from two different tools" has not been done.
- **§15 backup video:** not recorded. This needs a person.
- **§15.1 benchmark:** uses 3 scripted agents, not 4. It reports `fixups_needed` instead of "time to green build" (explained in the results).
- **Optional LLM flag (§11.4):** not built. It is optional, and no criterion needs it.

## Known limitations (by design or deferred)

- **No per-project access control.** Any valid token can read and act on any project. The README defines no membership model.
- **The claimant is identified by branch name (§8.3).** Two agents on identically named branches (for example both on `main`) are treated as one claimant, and claims without a branch never count as "own" in verify.
- **Paths are compared case-sensitively**, like Git. On case-insensitive file systems, `App.py` and `app.py` are different claims.
- **Blast radius is name matching ("likely impact")**, computed once when the contract is declared.
- **The dashboard loads Alpine.js and Cytoscape.js from a CDN** with pinned versions but no SRI hashes. The demo machine needs internet access.
- **Sessions.** The SSE stream does not re-check the token after a rotation until the client reconnects, and logging out deletes the cookie without revoking the token.
- **Write serialization.** Every agent call takes a short SQLite write transaction, because it is also the heartbeat. That is fine at hackathon scale and serialized under load.
- **Webhook redeliveries are not de-duplicated** by delivery id. The handlers are idempotent, so a replay changes nothing.

## Next steps

1. Review this branch, then commit it (on your approval).
2. Run one real two-tool session (for example Claude Code and Codex) and record the results in `docs/tool_integration.md`.
3. Build and run the Docker image on a machine with Docker, and record the result.
4. After merging to `main`, run the GitHub Action on a test PR and point a real webhook at the server.
5. Record the backup demo video (checklist in `docs/demo_runbook.md`).
6. Optional: add SRI hashes to the CDN scripts, or vendor them, so the demo works offline.
