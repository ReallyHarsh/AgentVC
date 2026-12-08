# Implementation log

A record, in order, of how the implementation was built, what went wrong and how it was fixed.
All the work after `886bae3` is uncommitted on `feature/soham-contribution`.

## Before the implementation (committed)

| Commit | Date (IST) | Author | Content |
|---|---|---|---|
| `66ebc2d` | 2026-12-06 21:49 | Harsh Patel | Initial commit |
| `d5622e4` | 2026-12-06 21:54 | Harsh Patel | README (the project brief) |
| `886bae3` | 2026-12-07 10:12 | sohamgarg2005 | Empty README §13 scaffold, fast-forwarded into `main` |

## Implementation (2026-12-07, uncommitted)

### Phase 1: storage, claim engine, events, REST and CLI core
- **Built:**
  - The schema with migration `001_initial.sql` and repository interfaces with a SQLite implementation.
  - Path normalization and overlap rules (`services/paths.py`).
  - `claim_service`, `lease_service`, `event_service` with per-type payload models, and `notice_service`.
- **Problems and fixes:**
  - A test fixture failed with `NotADirectoryError` because its base folder was missing; it now creates the folder.
  - `pathspec`'s `gitwildmatch` was deprecated; switched to `GitIgnoreSpec`.
- **Tests:** claim engine and concurrency, 38 passed. Exactly one claim is granted out of 40 parallel threads, and out of 8 parallel processes.

### Phase 2: REST API, CLI, MCP, rules generator
- **Built:**
  - All §9.2 routes as thin wrappers, with auth dependencies, the `X-AVCS-Agent` header (which doubles as the heartbeat) and agent sessions.
  - The Typer CLI, the `httpx` client, `avcs init` with managed rules blocks, and the `avcs-mcp` stdio server.
- **Problems and fixes:**
  - The MCP server exited at once. The editable install had copied the then-empty `mcp/avcs_mcp.py` into site-packages. Fixed with hatch `only-include` plus a `sources` mapping, then a clean reinstall.
  - MCP SDK v2 renamed `FastMCP` to `MCPServer` and switched result fields to snake_case. It also hid `RuntimeError` messages, so errors are now raised as `ToolError`.
- **Research:** the MCP config format and rules file of each agent tool were checked against the official docs; see `docs/tool_integration.md`.
- **Tests:** API 20, CLI 3 and MCP 2, all passing.

### Phase 3: enforcement
- **Built:**
  - `verify_service` and `avcs verify` (pre-push ranges from stdin, `--staged`, `--ci`, 2 s local timeout).
  - The hook templates and their install/uninstall.
  - The composite GitHub Action and workflow template, and the webhook receiver with HMAC checks, repo URL matching and push/merge/delete handling.
- **Tests:** verify 7 (incl. a real git pre-push hook) and webhooks 9, all passing.

### Phase 4: contracts, inbox, dashboard core
- **Built:**
  - `contract_service`, blast radius (`ast` plus `git grep -w -F`) and the read-only git mirror.
  - The analysis worker thread.
  - The SSE stream, the dashboard (Jinja2, Alpine.js, Cytoscape.js) and cookie login.
- **Tests:** blast radius 6 and dashboard/SSE 3, all passing.

### Phase 5: wow layer
- **Built:**
  - The merge forecast (`git merge-tree --write-tree`, with throttling and change-only events).
  - The honesty score.
  - Replay through the shared reducer.
  - The rule-based brief.
- **Tests:** forecast and honesty 5, all passing.
- **Browser check:**
  - The dashboard updated live while the scripted agents ran.
  - The graph, matrix, honesty cards and replay worked.
  - After a server restart it reconnected and received event #31 exactly once.
- **Bugs fixed after the browser check:**
  - Replay showed live data on agent cards.
  - The matrix included branches with no claims.
  - The graph layout was clipped; added padding.

### Phase 6: demo, benchmark, packaging, docs
- **Built:** `demo/sample_app` (app and tests), `demo/scripted_agents.py` and `bench/run_benchmark.py`.
- **Problem and fix:** the demo's CI check ran after Asha's merge had released her claim, so Cara was not blocked. The check now runs before the merges.
- **Benchmark (3 runs):**
  - Without AgentVCS: 1 conflict and 0 of 3 runs green.
  - With AgentVCS: 0 conflicts and 3 of 3 runs green.
- **Packaging:**
  - Added the Dockerfile, compose file, `.env.example` and `.dockerignore`.
  - Built the wheel and installed it into a clean venv. The server, static files, MCP import and `avcs init` all worked.
- **Docs:** wrote `decisions.md`, `tool_integration.md`, `architecture.md`, `demo_runbook.md` and `demo/scenario.md`. Each claim in them was checked against the code; seven inaccurate statements were corrected.
- **Checks:**
  - Full suite: 95 passed.
  - Demo app tests: 3 passed.
  - `compileall` passed; one unused import was removed.
  - Real `avcs-server` start: `/healthz` 200, unauthenticated requests 401, unsigned webhook 401.

### Final review (requested by the user)
- **Environment:**
  - Docker is not installed on Windows or in WSL Ubuntu, so the image could not be built.
  - Python 3.12 is not available.
  - WSL Ubuntu has Python 3.14 but no `pip` or `venv`; installing them needs `sudo apt`, which was not done.
- **Security fixes:**
  - CSRF on cookie-authenticated POSTs: now require `X-AVCS-CSRF: 1`. Verified by a test, and in a real browser: Force works from the dashboard, and a POST without the header gets 403.
  - Fork PR merges were closing claims on same-named internal branches; fork PRs are now ignored.
- **Tests added for previously untested paths:**
  - Force refused on protected paths.
  - Lease range validation.
  - `avcs-admin` commands.
  - The pre-commit hook with `--staged`, and hooks uninstall.
  - Webhook body over 5 MiB returns 413.
  - Fork PR handling.
- **Docs:**
  - Corrected the webhook missing-secret status code (503, not 401).
  - Documented that a private repo mirror needs server-side git credentials.
- **Result of the final full run:** see `PROGRESS.md`.

### Addendum fixes and offline readiness (2026-12-08, `feature/addendum-fixes`)
- **Claim & policy fixes:**
  - Persisted contested claims in `claims` (`status='contested'`) and updated `POST /claims/{id}/force` to abandon displaced overlapping active exclusive claims (`claim.abandoned` + `claim_taken_over` notices).
  - Updated `POST /claims/{id}/approve` to transition conflicting pending claims to `status='contested'` and commit before returning `409 Conflict`.
  - Added default-branch guardrail (`400` on `default_branch` or empty/detached HEAD) and anti-squatting guardrail (`400` on single-segment top-level exclusive directory claims or `> 25` files).
  - Added `PUT /projects/{id}/policies` (authenticated human), `avcs init --sync`, `avcs config push`, and `pathspec` protected-pattern matching.
- **Agent & analysis upgrades:**
  - Accepted `X-Agent-Id` (primary) and `X-AVCS-Agent` (alias); cached sessions in `.avcs/session.json` (gitignored by `avcs init`); preferred `(project, branch, agent_id)` in `verify`.
  - Piggybacked `unread_notices` on agent responses and printed an unread-notices banner in `avcs verify`.
  - Added `old_symbol`/`new_symbol` support on contracts (`002_contract_new_symbol.sql`), best-effort `inferred_shared` Python import analysis (`deps` job), `merge-tree -z` parsing, three-dot `default_branch...branch` honesty diffs, `POST /admin/sync`, `avcs webhook simulate`, and `server.bootstrap` / `avcs bootstrap`.
  - Added `tests/test_mcp_stdio.py` verifying raw JSON-RPC `stdout` hygiene.
- **Offline dashboard & 5-run benchmark:**
  - Vendored Cytoscape.js (`3.30.2`) and Alpine.js (`3.14.1`) into `web/static/vendor/` and removed CDN script tags from `web/templates/dashboard.html`.
  - Ran `bench/run_benchmark.py --runs 5` (`benchmark-20261208T170833Z.*`): 0/5 green without AgentVCS vs 5/5 green with AgentVCS.
