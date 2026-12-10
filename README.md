# AgentVCS

**Air-traffic control for AI coding agents.**

AgentVCS is a shared **intent ledger, contract-notification, and enforcement layer** that sits on top of Git. It coordinates multiple developers' AI coding agents (Antigravity, OpenCode, Claude Code, Codex, or shell agents) working on the same repository—stopping overlapping edits before duplicate work happens, computing interface blast radius before breaking changes land, and enforcing claims via local Git hooks and CI.

> **Core rule:** Git holds your code; AgentVCS holds **intent** (claims, interface contracts, notices, decisions, and an event-sourced log). The server never stores source code or executes repository code.

---

## Table of Contents

- [How the System Works](#how-the-system-works)
- [Prerequisites](#prerequisites)
- [Running the Server](#running-the-server)
  - [Option 1: Local Python Setup](#option-1-local-python-setup)
  - [Option 2: Docker & Compose (VPS / Production)](#option-2-docker--compose-vps--production)
  - [Server Environment Variables](#server-environment-variables)
- [Registering Users & Projects (`avcs-admin` / `avcs bootstrap`)](#registering-users--projects-avcs-admin--avcs-bootstrap)
- [Connecting a Repository & AI Agents](#connecting-a-repository--ai-agents)
- [Using the Dashboard](#using-the-dashboard)
- [GitHub CI & Webhooks](#github-ci--webhooks)
- [Quick Scripted Demo & Benchmark](#quick-scripted-demo--benchmark)
- [Running the Test Suite](#running-the-test-suite)
- [Documentation Index](#documentation-index)

---

## How the System Works

```text
  Developer Machine (Antigravity / OpenCode / Claude Code / Codex / Shell)
  ├── Soft layer:  AGENTS.md / CLAUDE.md protocol (written by `avcs init`)
  ├── Coop layer:  avcs-mcp (stdio MCP)  or  avcs CLI  --> Bearer + X-Agent-Id
  └── Hard layer:  .git/hooks/pre-push (& pre-commit)  --> `avcs verify`
                                       |
                                       v
  +------------------------ FastAPI Server (server/main.py) ------------------------+
  |  server/api/*         Thin REST routes + Pydantic validation + CSRF/Bearer auth |
  |  server/services/*    Atomic claim engine, leases, contracts, notices, verify   |
  |  server/storage/*     Repository interfaces + SQLite (WAL, BEGIN IMMEDIATE)     |
  |  server/analysis/*    Background worker: blast radius, forecast, honesty, deps  |
  |  server/gitmirror.py  Read-only bare mirror per project                         |
  |  web/                 Offline-ready dashboard (Alpine.js + Cytoscape.js + SSE)  |
  +---------------------------------------------------------------------------------+
           ^                                                   ^
           | POST /webhooks/github (HMAC)                      | `avcs verify --ci`
     GitHub Webhooks                                    GitHub Action (action/action.yml)
```

1. **Before editing:** Agents call `get_ledger` / `get_brief` and `claim` files or subdirectory prefixes (`app/billing/`) with an `intent` on a feature branch (claims on `main` / `default_branch` or overly broad top-level directories like `src/` are rejected).
2. **Atomic arbitration:** Overlapping `exclusive` claims return `contested` (naming the holder and intent) and are persisted as audit rows that admins can override with `Force` (except on `protected` paths, which require `Approve`). `shared` claims register dependencies and receive overlap notices.
3. **Interface contracts & blast radius:** Before changing a function signature, route, or schema, an agent calls `declare_interface_change` with `old_symbol` (the pre-change name). The background worker scans the read-only mirror (`ast` + `git grep`) and sends notices to affected agents.
4. **Three-layer enforcement:** Rules files (`AGENTS.md`/`CLAUDE.md`) guide behavior; MCP/CLI coordinates claims; `avcs verify` enforces them in Git hooks (fail-soft offline locally) and GitHub Actions (fail-hard in CI).

---

## Prerequisites

- **Python:** `3.12+` (tested on `3.13.4` and targeted for `3.12` in Docker)
- **Git:** `2.38+` (required for `git merge-tree --write-tree` in the Merge Forecast Matrix; older Git degrades forecasts to `unknown`)
- **Docker** (optional, for containerized deployment)

---

## Running the Server

### Option 1: Local Python Setup

#### 1. Clone and install in a virtual environment

**Windows (PowerShell):**
```powershell
git clone https://github.com/ReallyHarsh/AgentVC.git
cd AgentVC
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

**macOS / Linux:**
```bash
git clone https://github.com/ReallyHarsh/AgentVC.git
cd AgentVC
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

#### 2. Configure environment and start `avcs-server`

**Windows (PowerShell):**
```powershell
$env:AVCS_HOST = "127.0.0.1"          # Use "0.0.0.0" to accept LAN/Tailscale connections
$env:AVCS_PORT = "8000"
$env:AVCS_DB_PATH = "data\avcs.db"
$env:AVCS_MIRROR_DIR = "data\mirrors"
$env:AVCS_WEBHOOK_SECRET = "change-me-to-a-long-random-string"
avcs-server
```

**macOS / Linux:**
```bash
export AVCS_HOST="127.0.0.1"          # Use "0.0.0.0" for LAN/Tailscale access
export AVCS_PORT="8000"
export AVCS_DB_PATH="data/avcs.db"
export AVCS_MIRROR_DIR="data/mirrors"
export AVCS_WEBHOOK_SECRET="change-me-to-a-long-random-string"
avcs-server
```

Verify the server is running:
- **Health check:** `http://127.0.0.1:8000/healthz` → `{"ok": true, ...}`
- **OpenAPI / Swagger UI:** `http://127.0.0.1:8000/docs`
- **Dashboard:** `http://127.0.0.1:8000`

---

### Option 2: Docker & Compose (VPS / Production)

AgentVCS runs as a single container (`python:3.12-slim` + `git`) with a persistent volume mounted at `/data` for SQLite WAL and bare Git mirrors.

1. Copy `.env.example` to `.env` and set a strong `AVCS_WEBHOOK_SECRET`:
   ```bash
   cp .env.example .env
   ```
   If serving behind an HTTPS reverse proxy (e.g., Caddy or Nginx), set `AVCS_COOKIE_SECURE=true` in `.env`.

2. Build and start:
   ```bash
   docker compose up -d --build
   docker compose ps
   curl http://127.0.0.1:8000/healthz
   ```

3. *(Recommended for public internet)* Put Caddy in front for automatic TLS:
   ```caddyfile
   avcs.yourdomain.com {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   > **Important:** Keep replicas at **1** and keep `/data` on a persistent volume. Do not deploy SQLite + the background worker on ephemeral/stateless containers.

---

### Server Environment Variables

| Variable | Default | Description |
|---|---|---|
| `AVCS_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` for remote/Docker access) |
| `AVCS_PORT` | `8000` | HTTP port |
| `AVCS_DB_PATH` | `data/avcs.db` | SQLite database file path (`/data/avcs.db` in Docker) |
| `AVCS_MIRROR_DIR` | `data/mirrors` | Bare Git mirrors directory (`/data/mirrors` in Docker) |
| `AVCS_WEBHOOK_SECRET` | `""` | GitHub webhook HMAC-SHA256 secret (`/webhooks/github` returns `503` if unset) |
| `AVCS_MIRROR_REFRESH_SECONDS` | `60` | Background mirror refresh interval (`0` disables timer) |
| `AVCS_FORECAST_THROTTLE_SECONDS` | `3` | Minimum seconds between forecast recomputations per branch pair |
| `AVCS_COOKIE_SECURE` | `false` | Set `true` when serving dashboard over HTTPS |
| `AVCS_START_WORKER` | `true` | Enable background `AnalysisWorker` thread |
| `AVCS_LOG_LEVEL` | `INFO` | Logging verbosity |

---

## Registering Users & Projects (`avcs-admin` / `avcs bootstrap`)

`avcs-admin` operates directly on `AVCS_DB_PATH` on the server machine (tokens are shown once and stored as SHA-256 hashes):

```bash
# Local Python (use the same AVCS_DB_PATH as avcs-server):
avcs-admin add-human admin --admin
avcs-admin add-human asha
avcs-admin add-human ben
avcs-admin add-project my-app --repo-url https://github.com/org/my-app.git

# Inside Docker:
docker compose exec agentvcs avcs-admin add-human admin --admin
docker compose exec agentvcs avcs-admin add-project my-app --repo-url https://github.com/org/my-app.git
```

For quick local testing/demos, one-command bootstrap creates `asha`, `ben`, `cara`, `admin`, and a project:
```bash
avcs bootstrap --project demo --repo-url /path/to/origin.git
# or: python -m server.bootstrap --project demo
```

### Revoking access

Admins can revoke access from the dashboard (**Access** page) or the server machine. There are two levels, and the server enforces both:

```bash
avcs-admin revoke-human ben --reason "left the project"   # token refused everywhere (401); live claims abandoned
avcs-admin restore-human ben                              # same token works again (rotate-token if it may have leaked)
avcs-admin list-humans                                    # shows who is revoked, when and by whom
```

- **Revoking a person** disables their personal token for the REST API, CLI, MCP, CI and the dashboard. Open dashboard tabs are signed out within a few seconds, because the live event stream re-checks access.
- **Revoking an agent session** (dashboard only) refuses that session's `X-Agent-Id` with 403. The same tool and label cannot register again until it is restored. The person's other sessions keep working.
- Either way, the revoked agents' active, stale and pending claims are abandoned so teammates are not blocked. `agent.revoked` / `human.revoked` events are recorded on the ledger.
- Guardrails: admins cannot revoke themselves, and the last active admin cannot be revoked.

The REST endpoints are `POST /agents/{agent_id}/revoke|restore` and `POST /admin/humans/{name}/revoke|restore` (admin only), plus `GET /admin/humans`.

> **Private repositories:** `GitMirror` runs `git clone --mirror` non-interactively. For private repos, configure a read-only SSH deploy key or git credential helper on the server machine.

---

## Connecting a Repository & AI Agents

On each developer's machine (with `avcs` and `avcs-mcp` installed):

```bash
cd /path/to/target-repo
git checkout -b feat/my-task

# 1. Initialize config, rules blocks (AGENTS.md / CLAUDE.md), hooks, MCP configs, and CI workflow:
avcs init --server http://127.0.0.1:8000 --project my-app --mcp antigravity,opencode,claude_code,codex --ci-workflow

# 2. Authenticate (saves token to ~/.avcs/credentials.json; or set AVCS_TOKEN env var):
avcs login

# 3. Optional: sync .avcs/config.yml policies (protected paths, limits, require_claim) to server:
avcs config push
```

### MCP Config Files Generated
- **Antigravity:** `.agents/mcp_config.json` (`AVCS_TOOL=antigravity`)
- **OpenCode:** `opencode.json` (`AVCS_TOOL=opencode`; copy to `opencode.jsonc` if your OpenCode setup expects `.jsonc`)
- **Claude Code:** `.mcp.json` (`AVCS_TOOL=claude_code`)
- **Codex CLI:** `.codex/config.toml` (`AVCS_TOOL=codex`)

> **PATH note:** If `avcs-mcp` is installed inside a project `.venv` rather than globally, either install globally (`pipx install .` / `uv tool install .`), activate the venv before starting your tool, or put the absolute path to `avcs-mcp` / `avcs-mcp.exe` in your tool's MCP config `command`. See [docs/tool_integration.md](file:///d:/IEEECS/InternalHack/docs/tool_integration.md) for details.

### CLI Quick Reference (Universal Fallback)
```bash
avcs status                                # Inspect active claims, contracts, decisions
avcs brief app/auth.py -t "Refactor auth"  # Situational brief before starting
avcs claim app/auth.py -i "JWT middleware" # Exclusive claim (--shared for dependency)
avcs check app/auth.py                     # Read-only availability check
avcs declare app.auth.get_current_user --kind signature --before "f(token)" --after "f(request)" --new-symbol get_session_user
avcs inbox                                 # Read and mark notices read
avcs release <claim_id> -s "Done"          # Release claim with handoff summary
avcs verify --staged                       # Verify staged changes manually
avcs webhook simulate --event push --branch feat/my-task  # Offline webhook simulation
```

---

## Using the Dashboard

Open `http://127.0.0.1:8000` and sign in with any human token (all frontend JS/CSS assets are vendored locally in `web/static/vendor/` so the dashboard works offline). The dashboard is dark by default and has a light theme. A sidebar groups the pages; every page has its own URL fragment (`#claims`, `#warnings`, ...), so pages can be bookmarked. The top bar shows the project, the repository and default branch, the online agents, the live/replay status and a notification bell for collisions, blocks, revocations, approvals and forecast conflicts.

**Workspace**
- **Overview:** Six tiles computed from the ledger (agents, active claims, stale claims, pending approvals, current conflicts, events). Below them are an activity chart, the claim status breakdown, a "Needs attention" list (including critical agent warnings), recent activity and the agent roster.
- **Agents:** One card per tool session, showing presence, claims, unread notices, warning count, the honesty meter, claimed paths and undeclared edits. Admins can **Send notice** (as an info notice or a recorded **warning**) and **Revoke** or **Restore** a session.
- **Access:** Every agent session and person, with their access status (active, session revoked, owner revoked), who revoked them, when and why. Admins can revoke or restore them; see [Revoking access](#revoking-access).

**Coordination**
- **Claims:** Awaiting approval, active, stale and recently released or abandoned claims. You can filter or search, and claims another agent was refused against carry a **Contested** badge. Admins can **Approve** protected claims; any live claim can be **Released**. Both actions ask for confirmation first.
- **Conflicts:** Collisions, verify blocks, undeclared edits and approvals. Each item is labelled open or resolved. Admins can **Force** a contested attempt; you must type `force` to confirm.
- **Agent warnings:** Coordination rule breaks per agent, with severity, reason, files and time. Severities are Critical, High, Medium and Low. Every warning is derived from a ledger event: refused claims, edits without or outside a claim, protected-path edits, expired leases, admin warnings and revocations. Warnings follow the replay position.

**Analysis**
- **Repository heatmap:** Path activity grouped by directory, with a heat scale and collision and protected-path markers.
- **Interface contracts:** Declared signature, schema and route changes with author, branch, before/after diff, status (proposed / committed / merged) and an impact summary.
- **Blast radius:** For one contract, shows the **direct impact** (files that reference the target, found with Python `ast` and `git grep`) and the **downstream agents** (those holding claims on those files, who are notified). An interactive Cytoscape graph supports hover tracing, node details, zoom and fit. Pending, failed and empty analyses are shown as such. Transitive dependencies are not computed.
- **Merge forecast:** A `git merge-tree` risk matrix between active branches, plus a ranked list of branch pairs.

**Activity and tools**
- **Decisions & inbox:** The shared decision log and the notices delivered to agents.
- **History & replay:** A searchable table of every ledger event with its JSON payload. The replay bar at the bottom steps, plays or scrubs through history; admin actions are disabled while replaying.
- **Connect session** and **Administration:** CLI/MCP setup snippets, **Sync Mirror**, project policies (with a diff of pending changes), presenter mode and the **Live Demo Presenter Checklist**.

---

## GitHub CI & Webhooks

1. **Pull Request Gate (`action/action.yml`):**
   `avcs init --ci-workflow` writes `.github/workflows/agentvcs.yml`. In your GitHub repo settings, configure:
   - **Secret:** `AVCS_TOKEN`
   - **Variable:** `AVCS_SERVER_URL`
2. **Webhook Sync (`POST /webhooks/github`):**
   In GitHub **Settings → Webhooks**, set Payload URL to `https://<server>/webhooks/github`, Content type `application/json`, Secret = `AVCS_WEBHOOK_SECRET`, and events `push`, `pull_request`, `delete`.

---

## Quick Scripted Demo & Benchmark

Run the deterministic 3-agent demo (`asha/codex`, `ben/claude_code`, `cara/opencode`) against a local `avcs-server` (with `AVCS_WEBHOOK_SECRET=demo-secret`):

```powershell
# PowerShell
$env:AVCS_DB_PATH = "data\avcs.db"
python demo\scripted_agents.py --server http://127.0.0.1:8000 --webhook-secret demo-secret --bootstrap --pause 3
```

Run the A/B benchmark (starts an in-process server with a throwaway DB and writes `.json`/`.md` reports to `bench/results/`):

```bash
python bench/run_benchmark.py --runs 5
```

---

## Running the Test Suite

```bash
# Full suite (unit, concurrency, API, CLI, MCP stdio, verify, webhooks, blast radius, forecast, dashboard, demo)
python -m pytest

# Sample app tests
python -m pytest demo/sample_app/tests
```

---

## Documentation Index

- [docs/tool_integration.md](file:///d:/IEEECS/InternalHack/docs/tool_integration.md) — Per-tool MCP & rules integration details
- [docs/demo_runbook.md](file:///d:/IEEECS/InternalHack/docs/demo_runbook.md) — Live and scripted demo setup, Docker deployment, and backups
- [demo/scenario.md](file:///d:/IEEECS/InternalHack/demo/scenario.md) — Stage walkthrough script
