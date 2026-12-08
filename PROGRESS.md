# Progress

As of 2026-12-08 (`feature/addendum-fixes`).

**Rule used in this file:** "Verified" means it was actually run, either by an automated test or by
hand, and the method is named. Anything else is listed under "Unverified" or "Not done".

## Latest verification run

| Check | Result |
|---|---|
| `python -m pytest` (13 test files) | **116 passed** (Windows 11, Python 3.13.4, Git 2.51.0) |
| `demo/sample_app` tests | 3 passed |
| `compileall` | Clean |
| `python -m pytest tests\test_dashboard_sse.py` | **5 passed** after shadcn-inspired Zinc Dark UI redesign (`style.css?v=3`, `dashboard.html`, `login.html`) |
| Real two-tool MCP session | **Verified** live with **Antigravity** (`asha`) + **OpenCode** (`ben`) on `http://127.0.0.1:8000`: claim, contract blast radius, `inferred_shared`, and release all executed end-to-end |
| Offline dashboard assets | Cytoscape.js (`3.30.2`) and Alpine.js (`3.14.1`) vendored in `web/static/vendor/`; verified served at 200 with zero CDN links in `dashboard.html` |
| Benchmark (`bench/run_benchmark.py --runs 5`) | Recorded in `bench/results/benchmark-20261208T170833Z.*` (5/5 green with AgentVCS, 0/5 without) |
| Real `avcs-server` process & wheel build | Checked on `main` prior to `feature/addendum-fixes`; re-verify wheel/docker on Linux before stage |

## Completed and verified

**Phase 1:**
- All §6 overlap rules.
- Idempotent re-claim, stale takeover, protected approval, lease expiry, sweeps and ordered replay.
- Concurrency: exactly one claim granted out of 40 threads, and out of 8 processes.

**Phase 2:**
- Agent sessions, `.avcs/session.json` caching, and `avcs init`.
- `avcs-mcp` over real stdio (`test_mcp.py` + `test_mcp_stdio.py`) AND live two-tool run with **Antigravity** (`asha`) + **OpenCode** (`ben`) claiming, declaring a contract, seeing blast radius, and releasing.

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
| Real agent tools (Claude Code, Codex) via MCP | Not installed locally (`Antigravity` + `OpenCode` verified live) | `docs/tool_integration.md` |
| GitHub Action (`action/action.yml`) on a real PR | It references `ReallyHarsh/AgentVC/action@main`, which does not exist until this work is on `main` | Merge, add the workflow to a test repo, open a PR that edits another agent's file |
| Real GitHub webhooks | No public server URL | Point a test repo's webhook at a reachable server |
| Docker image and compose | Docker is not installed (not on Windows, not in WSL) | `docker compose up -d --build`, then `/healthz` |
| Python 3.12 | Only 3.13.5 is available | Run the suite on 3.12 (the Docker image uses 3.12) |
| Linux / macOS | Only Windows was tested. WSL has no `pip` or `venv` | Run the suite on Linux |
| Private repository mirror | No credentials configured | A deploy key plus an SSH `repo_url` |
| OpenCode project config (`opencode.json` / `opencode.jsonc`) | Verified live with OpenCode | — |

## Not done

- **§14 Phase 2 acceptance:** Done for Antigravity + OpenCode (claim, contract, blast radius, release verified live).
- **§15 backup video:** not recorded. This needs a person.
- **§15.1 benchmark:** uses 3 scripted agents, not 4. It reports `fixups_needed` instead of "time to green build" (explained in the results).
- **Optional LLM flag (§11.4):** not built. It is optional, and no criterion needs it.

## Known limitations (by design or deferred)

- **No per-project access control.** Any valid token can read and act on any project. The README defines no membership model.
- **The claimant is identified by branch name (§8.3).** Two agents on identically named branches (for example both on `main`) are treated as one claimant, and claims without a branch never count as "own" in verify.
- **Paths are compared case-sensitively**, like Git. On case-insensitive file systems, `App.py` and `app.py` are different claims.
- **Blast radius is name matching ("likely impact")**, computed once when the contract is declared.
- **Dashboard assets are vendored locally** under `web/static/vendor/` so the UI works offline without internet access.
- **Sessions.** The SSE stream does not re-check the token after a rotation until the client reconnects, and logging out deletes the cookie without revoking the token.
- **Write serialization.** Every agent call takes a short SQLite write transaction, because it is also the heartbeat. That is fine at hackathon scale and serialized under load.
- **Webhook redeliveries are not de-duplicated** by delivery id. The handlers are idempotent, so a replay changes nothing.

## Next steps

1. Merge `feature/addendum-fixes` into `main`.
2. Run one real two-tool session (for example Claude Code and Codex) and record the results in `docs/tool_integration.md`.
3. Build and run the Docker image on a machine with Docker, and record the result.
4. After merging to `main`, run the GitHub Action on a test PR and point a real webhook at the server.
5. Record the backup demo video (checklist in `docs/demo_runbook.md`).
