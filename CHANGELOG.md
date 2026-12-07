# Changelog

All notable changes to this project. Dates are UTC.

## [Unreleased] - 0.1.0

Everything below is uncommitted work on `feature/soham-contribution`, built on top of `886bae3`
("Initialize project structure"). The "Verified" column says how each item was checked. An item
marked *not verified* has not been run.

### Added

| Area | Change | Verified |
|---|---|---|
| Storage | SQLite schema (README §10, plus `claims.lease_seconds`, `claims.approved_by`, `contracts.branch`), migration runner, repository interfaces, WAL, `BEGIN IMMEDIATE` per write | Unit and concurrency tests |
| Claim engine | Claim, check, release, heartbeat, approve and force. All §6 overlap rules, idempotent re-claim, stale takeover, protected approval, leases and sweeps | 42 tests (claim engine + concurrency), incl. 40-thread and 8-process races |
| Event log | 23 event types with per-type Pydantic payloads, sequenced replay | Tests |
| REST API | All §9.2 endpoints, plus `/brief`, `/projects`, `/login`, `/logout`. OpenAPI at `/docs` | Tests, real server start |
| Auth | Per-human tokens stored as SHA-256 hashes. Admin gate on force, approve and releasing others' claims. Agent sessions checked against the token's human | Tests |
| CLI (`avcs`) | `init`, `login`, `status`, `claim`, `check`, `release`, `inbox`, `declare`, `decide`, `brief`, `verify`, `hooks install/uninstall` | Tests, run from the built wheel |
| Admin CLI (`avcs-admin`) | `add-human`, `rotate-token`, `list-humans`, `add-project`, `list-projects` | Tests |
| MCP (`avcs-mcp`) | The 8 §9.1 tools, a `task_start` prompt and an `avcs://ledger` resource, over stdio | Official MCP client over real stdio. **Real agent tools not verified** |
| Rules and configs | `avcs init` writes `.avcs/config.yml`, the §8.1 protocol into AGENTS.md and CLAUDE.md, MCP configs for 4 tools, and the CI workflow | Tests (file contents). **Not verified in the real tools** |
| Enforcement | `avcs verify` (local fail-soft, `--ci` fail-hard), pre-push and pre-commit hooks | Real git hooks in tests |
| GitHub Action | Composite action running `avcs verify --ci` | **Not verified** (never run on GitHub) |
| Webhooks | HMAC-verified push, pull_request and delete handling; claim release, abandon, and contract status | Signed simulated requests. **Real GitHub not verified** |
| Analysis | Read-only bare mirror, blast radius (`ast` and `git grep`), merge forecast (`git merge-tree`), honesty score; background worker | Tests with real git repos |
| Dashboard | Login, claim board, conflict feed, heatmap, forecast matrix, blast graph, agent cards, inbox, decisions, ticker, replay, admin actions, SSE with `Last-Event-ID` | Tests and manual browser checks |
| Brief | Rule-based situational brief | Tests |
| Demo | `demo/sample_app` (FastAPI app and tests), `demo/scripted_agents.py` fallback, `demo/scenario.md` | Tests, manual live run |
| Benchmark | `bench/run_benchmark.py`, results in `bench/results/` | 3 runs recorded |
| Packaging | `pyproject.toml` (hatchling wheel, 4 console scripts), Dockerfile, `docker-compose.yml`, `.env.example`, `.dockerignore`, `.gitignore` | Wheel built and installed in a clean venv. **Docker image not built** |
| Docs | `docs/architecture.md`, `decisions.md`, `tool_integration.md`, `demo_runbook.md`, `CHANGELOG.md`, `IMPLEMENTATION_LOG.md`, `PROGRESS.md` | Checked against the code by hand |

### Security fixes made during the final review

- **CSRF on cookie-authenticated POSTs.** The dashboard's admin actions (force, approve, release) could be triggered by a page on another port of the same host, because SameSite=Strict still sends the cookie there. Cookie-authenticated POSTs now require `X-AVCS-CSRF: 1`. Verified by a test and in a real browser.
- **Fork PRs.** A merged PR from a fork whose branch name matched an internal branch closed that branch's claims. Fork PRs are now ignored. Verified by a test.

### Removed

- `.gitkeep` placeholders in `bench/results/`, `server/storage/migrations/`, `templates/hooks/`, `web/static/` and `web/templates/`. These folders now contain real files.
