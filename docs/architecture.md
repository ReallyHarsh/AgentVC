# Architecture

This is derived from README §4 and records how the code is actually organized. Deviations and
defaults are in `docs/decisions.md`.

```
 agent tool (Claude Code / Codex / OpenCode / Antigravity / any shell)
      |  reads AGENTS.md / CLAUDE.md (protocol)            git hooks: pre-push (+pre-commit)
      |                                                     |
  avcs-mcp (stdio)  ----+----  avcs CLI  -------------------+---- avcs verify
                        |  cli/client.py (httpx, bearer token, X-AVCS-Agent)
                        v
  +-------------------- FastAPI app (server/main.py) ---------------------------+
  |  server/api/*        thin routes: auth, validation, error mapping           |
  |  server/services/*   all business logic (claims, leases, contracts, ...)    |
  |  server/storage/*    repository interfaces + SQLite (WAL, BEGIN IMMEDIATE)  |
  |  server/sse.py       /stream from the event log                             |
  |  server/analysis/*   worker thread: blast radius, forecast, honesty         |
  |  server/gitmirror.py read-only bare mirror per project                      |
  |  web/                dashboard (Jinja2 + Alpine.js + Cytoscape.js)          |
  +-----------------------------------------------------------------------------+
        ^ POST /webhooks/github (HMAC)          ^ GitHub Action (action/action.yml) -> avcs verify --ci
```

## Layers

| Layer | Modules | Rules |
|---|---|---|
| Transport | `server/api/*.py`, `mcp/avcs_mcp.py`, `cli/main.py` | No business logic. REST validates input with Pydantic (`server/models/api.py`) and maps service errors to HTTP codes. MCP and CLI call REST through `cli/client.py`. |
| Services | `server/services/*.py` | Every state change happens here, inside one storage unit of work, and writes one or more events. Services raise `NotFound`, `Forbidden`, `Unauthorized`, `Conflict` or `Invalid` (`services/common.py`). |
| Storage | `server/storage/interfaces.py`, `sqlite_repo.py`, `migrations/` | A `Storage` gives `write()` (one `BEGIN IMMEDIATE` transaction) and `read()` units of work. Each unit of work exposes repositories for humans, projects, agents, claims, contracts, notices, decisions, policies, honesty, forecasts and events. Nothing outside `sqlite_repo.py` knows it is SQLite. |
| Analysis | `server/analysis/*.py`, `server/gitmirror.py` | Runs off the request path, in `AnalysisWorker` (a background thread plus a refresh timer). Jobs are `blast`, `push`, `honesty` and `refresh`. Any exception is logged and swallowed, so analysis can never fail a claim. Tests use `AnalysisRunner`, which runs jobs inline. |
| Dashboard | `server/api/dashboard.py`, `web/` | Server-rendered shell. State comes from `/ledger`, `/events`, `/agents`, `/forecast` and `/contracts/{id}`, and live updates from `/stream`. A single reducer (`web/static/reducer.js`) folds events for both the live view and replay. |

## Request lifecycle (claim)

1. `POST /claims` with `Authorization: Bearer <token>` and `X-AVCS-Agent: <agent_id>`.
2. `server/api/deps.py` hashes the token, loads the human, checks that the agent belongs to them, and renews that agent's leases (the heartbeat).
3. `claim_service.claim` opens `storage.write()`, which is `BEGIN IMMEDIATE`, so concurrent claims are serialized. It then:
   - normalizes the paths and sweeps expired leases;
   - computes the overlaps against live claims;
   - decides the outcome: `contested`, `needs_approval` (writes a pending row) or `granted`/`granted_with_warnings` (writes the claim, takes over stale claims, notifies shared holders);
   - writes the events, then commits.
4. The response follows README §6.5.

## Events and real time

- Every service write appends to `events` (`seq` autoincrement). Payloads are validated against `server/models/events.py` before insert, so a malformed event fails the transaction.
- `/events?since=<seq>` replays events in order. `/stream` polls the table every 0.5 s and emits SSE frames with `id: <seq>`. Browsers resume automatically through `Last-Event-ID`.

## Git usage on the server

- **Mirrors.** `gitmirror.GitMirror` keeps `<AVCS_MIRROR_DIR>/<project>.git`, a `git clone --mirror` of `projects.repo_url`.
  - It is refreshed on push webhooks and on the timer.
  - Every git command gets safe config (no hooks, no `ext::` protocol, no prompts) and a timeout.
- **Forecast:** `git merge-tree --write-tree --name-only --no-messages` (Git ≥ 2.38).
- **Blast radius:** `git ls-tree`, `git grep -w -F` and `git cat-file blob`; the blobs are parsed with Python `ast` in memory.
- **Honesty:** `git diff --name-only` between the claim's base and the branch head.
- The server never checks out a working tree and never executes repository code.

## Client side

- `cli/workspace.py` finds the repo root and `.avcs/config.yml`, then loads the token (`AVCS_TOKEN`, or `~/.avcs/credentials.json`).
  - It detects the branch and `base_sha` (the merge base with the default branch).
  - It expands globs against tracked and untracked files with `pathspec`, into concrete files or directory prefixes.
  - It computes changed files for `verify`.
- `cli/init.py` writes the config, the rules blocks, the MCP configs, the hooks and the optional workflow.
- Hooks call `avcs verify --hook pre-push` (or `--staged` for pre-commit). Locally they fail soft; with `--ci` they fail hard.

## Deployment

One process (`avcs-server` = uvicorn + FastAPI + the worker thread). The data on one volume is:
- the SQLite database (`AVCS_DB_PATH`);
- the mirrors (`AVCS_MIRROR_DIR`).

See `docs/demo_runbook.md` for commands and Docker.
