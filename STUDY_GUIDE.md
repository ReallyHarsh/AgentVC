# AgentVCS — Complete Architecture & Engineering Study Guide

> **Personal learning reference (unstaged / untracked).**  
> Every file path, symbol name, database table, HTTP endpoint, limit, and behavior in this guide comes directly from the implementation in this repository.

---

## Table of Contents

1. [The Problem AgentVCS Solves (First Principles)](#1-the-problem-agentvcs-solves-first-principles)
2. [System Architecture & Codebase Map](#2-system-architecture--codebase-map)
3. [Identity, Authentication & Security Model](#3-identity-authentication--security-model)
4. [How MCP (`avcs-mcp`) Works](#4-how-mcp-avcs-mcp-works)
5. [How the CLI (`avcs`, `avcs-admin`) & Workspace Work](#5-how-the-cli-avcs-avcs-admin--workspace-work)
6. [How Git Hooks & CI Verification (`avcs verify`) Work](#6-how-git-hooks--ci-verification-avcs-verify-work)
7. [The Claim Engine, Path Normalization & Lease State Machine](#7-the-claim-engine-path-normalization--lease-state-machine)
8. [Interface Contracts, Blast Radius & Inferred Python Dependencies](#8-interface-contracts-blast-radius--inferred-python-dependencies)
9. [Bare Git Mirror, Merge Forecast Matrix & Claim Honesty](#9-bare-git-mirror-merge-forecast-matrix--claim-honesty)
10. [Storage Engine (SQLite WAL), Event Sourcing & Background Worker](#10-storage-engine-sqlite-wal-event-sourcing--background-worker)
11. [GitHub Webhooks & Real-Time SSE Dashboard](#11-github-webhooks--real-time-sse-dashboard)
12. [End-to-End Request Trace, Demo & Benchmark](#12-end-to-end-request-trace-demo--benchmark)
13. [Review & Architecture Q&A](#13-review--architecture-qa)

---

## 1. The Problem AgentVCS Solves (First Principles)

Git coordinates **snapshots after work is done** (commits, pushes, PR merges). When three developers each run an AI coding agent in parallel on feature branches:

1. **Duplicate / colliding work:** Agent A and Agent B edit the same file (`sample_app/auth.py`) at the same time on different branches. Neither knows until PR merge time—when one agent's work has to be thrown away or painfully resolved.
2. **Silent breaking interface changes:** Agent A changes `get_current_user(token: str)` to `get_current_user(request: Request)`. Meanwhile Agent B writes new code in `sample_app/tasks.py` against the old signature. Even if Git merges both branches **with zero textual conflict**, the build and tests break.
3. **Opaque drift & rule-breaking:** Agents occasionally edit files they never intended to touch (or touch sensitive files like `.github/workflows/`), and humans have no live visibility until reviewing a huge diff later.

### The Core Design Principle

> **Git holds your source code; AgentVCS holds intent.**  
> AgentVCS is an intent ledger, blast-radius notifier, and push/CI enforcement layer sitting *above* Git. The AgentVCS server **never** stores source code from client calls (`avcs verify` sends only file names), and **never executes** repository code (analysis uses Python `ast` + read-only `git` commands on a bare mirror).

### Defense in Depth: Three Coordination Layers

| Layer | Mechanism | What it enforces | Can an agent ignore it? |
|---|---|---|---|
| **1. Soft layer** | Managed protocol block in `AGENTS.md` / `CLAUDE.md` | Tells the LLM the workflow (`get_ledger` → `claim` → `declare_interface_change` → `inbox` → `release`) | Yes (LLMs can forget prompts) |
| **2. Cooperative layer** | MCP server (`avcs-mcp`) or shell CLI (`avcs`) | Serializes claims atomically, warns on shared dependencies, surfaces `unread_notices` on every call | Yes, unless enforced downstream |
| **3. Hard layer** | Git hooks (`pre-push`, optional `pre-commit`) + GitHub Action (`avcs verify --ci`) | Blocks commits/pushes/PRs modifying files held exclusively by another agent or protected paths without approval | Local hooks can be skipped with `--no-verify`, **PR CI cannot** |

---

## 2. System Architecture & Codebase Map

```text
+-----------------------------------------------------------------------------------+
| Developer Machine / CI Runner (Antigravity / OpenCode / Claude Code / Codex)      |
|                                                                                   |
|  AGENTS.md / CLAUDE.md       avcs-mcp (stdio JSON-RPC)        Git Hooks / CI      |
|  (Prompt protocol)           or `avcs` CLI (Typer)            pre-push / PR check |
|                                    |                                 |            |
|                                    +----------------+----------------+            |
|                                                     | HTTPS + Bearer Token        |
|                                                     | + X-Agent-Id                |
+-----------------------------------------------------|-----------------------------+
                                                      v
+-----------------------------------------------------------------------------------+
| AgentVCS Server (`server/main.py` — FastAPI + Background Analysis Thread)         |
|                                                                                   |
|  `server/api/*`          Thin REST endpoints + Cookie/CSRF & Bearer/Agent deps    |
|         |                                                                         |
|         v                                                                         |
|  `server/services/*`     Claim Engine, Leases, Contracts, Notices, Verify, Hooks  |
|         |                                        |                                |
|         v (short BEGIN IMMEDIATE txns)           v (queue.Queue jobs)             |
|  `server/storage/*`                      `server/analysis/*` + `gitmirror.py`     |
|  SQLite WAL (11 tables)                  Blast Radius (ast + git grep -w)         |
|  Append-only `events` log                Forecast (`git merge-tree --write-tree`) |
|         |                                Honesty (`diff` vs claimed paths)        |
|         +--------------------> `server/sse.py` (/stream + Last-Event-ID)          |
|                                         |                                         |
+-----------------------------------------|-----------------------------------------+
                                          v
                           Browser Dashboard (`web/`)
                           Alpine.js + AVCSReducer + Cytoscape.js
                           (Live view & time-travel Replay share one reducer)
```

### Repository Directory & Module Map

- **Packaging ([pyproject.toml](file:///d:/IEEECS/InternalHack/pyproject.toml)):**
  - Installs 4 console scripts via `hatchling`:
    - `avcs` → `cli.main:app` (agent/developer CLI)
    - `avcs-mcp` → `avcs_mcp:main` (MCP stdio server; `mcp/` intentionally has **no `__init__.py`** and maps `"mcp" = ""` in `[tool.hatch.build.targets.wheel]` so it never shadows the third-party `mcp` SDK package!)
    - `avcs-server` → `server.main:run` (Uvicorn FastAPI server)
    - `avcs-admin` → `server.manage:app` (DB admin CLI)
  - Packages `templates/` and `web/` inside `agentvcs_data/` so wheel installs and editable installs both locate templates cleanly via `server/resources.py`.
- **`server/`:**
  - `main.py` — `create_app()`, lazy `__getattr__` for `uvicorn server.main:app`, FastAPI lifespan starting/stopping `AnalysisWorker`, global `ServiceError` and `422` handlers, static mount `/static`.
  - `config.py` — `Settings.from_env()` reading `AVCS_DB_PATH`, `AVCS_MIRROR_DIR`, `AVCS_WEBHOOK_SECRET`, `AVCS_MIRROR_REFRESH_SECONDS` (default `60`), `AVCS_FORECAST_THROTTLE_SECONDS` (default `3.0`), `AVCS_START_WORKER`, `AVCS_COOKIE_SECURE`, `AVCS_LOG_LEVEL`.
  - `bootstrap.py` — One-command demo initializer (`avcs bootstrap` / `python -m server.bootstrap`) creating `admin`, `asha`, `ben`, `cara`, and a project.
  - `gitmirror.py` — Hardened bare Git mirror manager (`GitMirror`).
  - `sse.py` — Async Server-Sent Events streamer polling the SQLite `events` table by `seq`.
  - `api/` — Thin FastAPI routers (`agents.py`, `claims.py`, `contracts.py`, `ledger.py`, `inbox.py`, `events.py`, `verify.py`, `webhooks.py`, `admin.py`, `dashboard.py`, shared auth/dependencies in `deps.py`).
  - `models/` — Strict Pydantic request/response schemas (`api.py`, `ConfigDict(extra="forbid")`) and event payload documentation (`events.py`).
  - `services/` — All domain rules (`claim_service.py`, `lease_service.py`, `paths.py`, `contract_service.py`, `notice_service.py`, `verify_service.py`, `webhook_service.py`, `ledger_service.py`, `agent_service.py`, `auth_service.py`, `project_service.py`, `event_service.py`, `common.py`).
  - `analysis/` — Asynchronous jobs: `blast_radius.py`, `forecast.py`, `honesty.py`, `worker.py`.
  - `storage/` — Abstract interfaces (`interfaces.py`), SQLite WAL implementation (`sqlite_repo.py`), SQL schema (`migrations/001_initial.sql`, `migrations/002_contract_new_symbol.sql`).
- **`cli/`:**
  - `main.py` — Typer CLI (`init`, `login`, `status`, `claim`, `check`, `release`, `inbox`, `declare`, `decide`, `brief`, `verify`, `hooks install/uninstall`, `config push`, `webhook simulate`, `bootstrap`).
  - `client.py` — HTTP client (`AvcsClient`) using stdlib `urllib.request` by default (or `httpx.Client` if a custom transport is passed in tests), auto-managing `X-Agent-Id` session registration and cache invalidation.
  - `workspace.py` — Locates Git root, parses `.avcs/config.yml`, reads/writes `~/.avcs/credentials.json` and `.avcs/session.json`, resolves current branch & `base_sha`, expands globs locally, parses `pre-push` stdin ranges.
  - `init.py` — Renders `templates/` into `AGENTS.md`, `CLAUDE.md`, `.avcs/config.yml`, `.gitignore`, tool MCP configs, Git hooks, and GitHub Actions workflow.
- **`mcp/`:** `avcs_mcp.py` — Official `MCPServer` exposing 8 tools, 1 prompt, and 1 resource over stdio.
- **`web/`:** Minimalist shadcn-inspired dark UI (`dashboard.html`, `login.html`, `style.css`, `app.js`, `reducer.js`, vendored `alpine.min.js` & `cytoscape.min.js`).
- **`action/`:** `action.yml` — Composite GitHub Action running `avcs verify --ci`.
- **`demo/` & `bench/`:** FastAPI `sample_app/`, deterministic 3-agent demo (`scripted_agents.py`), `scenario.md`, and A/B benchmark (`run_benchmark.py`).

---

## 3. Identity, Authentication & Security Model

### Humans vs. Agent Sessions (Why Both Exist)

A developer (`human`) has **one** personal bearer token (`avcs_<32-byte urlsafe secret>`), generated by `avcs-admin add-human` (`auth_service.py`). Only its **SHA-256 hex digest** (`token_hash`) is stored in SQLite (`humans` table)—the plaintext token is printed once and never persisted server-side. Verification compares digests using constant-time `hmac.compare_digest`.

However, **one human often runs multiple AI tools simultaneously** (e.g., Antigravity on branch `feat-ui` and OpenCode on `feat-auth`). If endpoints only identified the human, AgentVCS couldn't distinguish which session owns which claim or where to deliver inbox notices!

Therefore AgentVCS separates:
1. **Human Auth (`Authorization: Bearer <token>`):** Proves *who* the developer is (`current_human` in `server/api/deps.py`).
2. **Agent Session Header (`X-Agent-Id: <agent_id>` or alias `X-AVCS-Agent`):** Identifies the specific `(project_id, human_id, tool, label)` session (`current_agent` in `server/api/deps.py`).
   - Ownership check (`agent_service.resolve_agent`): Looks up the agent row and **raises `403 Forbidden`** if `agent.human_id != caller.human_id` (nobody can spoof another teammate's `X-Agent-Id`).
   - Resolving the agent also triggers an automatic **lease heartbeat** (`lease_service.touch_agent`)!

### How Client Auto-Registration & Session Caching Work (`cli/client.py` + `cli/workspace.py`)

When `AvcsClient` makes its first agent-scoped request (`agent=True`), `ensure_session()`:
1. Computes a cache key (`session_cache_key`): SHA-256 prefix of `(server_url, project, tool, label, token_tag)`.
2. Checks `.avcs/session.json` inside the repo (automatically added to `.gitignore` by `avcs init`).
3. If absent, calls `POST /agents/session` with `{project, tool, label}` (`tool` defaults to `$AVCS_TOOL` or `"custom"`, `label` defaults to `$AVCS_AGENT_LABEL` or current Git branch). The SQLite `agents` table enforces `UNIQUE (project_id, human_id, tool, label)` via `upsert`.
4. **Stale Cache Recovery:** If the server DB was reset/wiped and the server returns `404` for a cached `agent_id`, `AvcsClient._request` clears the cached ID, calls `POST /agents/session` to get a fresh `agent_id`, and transparently retries the request once (`cli/client.py:99-106`).

### Dashboard Authentication & CSRF Protection (`server/api/dashboard.py`, `deps.py`)

- Browser `/login` submits the bearer token to `POST /login`, which sets an `HttpOnly`, `SameSite=Strict` cookie named `avcs_token` (with `Secure` controlled by `AVCS_COOKIE_SECURE`).
- Because `SameSite=Strict` still sends cookies across sibling ports/subdomains on the same site, every **non-safe** (`POST`/`PUT`/`DELETE`) cookie-authenticated request **must** include custom header `X-AVCS-CSRF: 1` (`deps.py:37-39`), otherwise the server returns `403 Forbidden`.

### Git Execution Hardening (`server/gitmirror.py`)

Even when pointing at external Git repositories, the server:
- Clones with `--mirror --quiet -- <repo_url>` (note `--` prevents flag injection from repo URLs or branch names).
- Passes safe overrides on every git call:
  - `-c protocol.ext.allow=never` (disables arbitrary `ext::` remote helpers)
  - `-c core.hooksPath=<os.devnull>` (never executes hooks inside mirrored repos)
  - `-c core.fsmonitor=false`
  - `GIT_TERMINAL_PROMPT=0` and `GIT_ASKPASS=""` (never hangs waiting for passwords)
  - Clears `GIT_DIR` / `GIT_WORK_TREE` from child environment
- Validates branch names against `_BRANCH_RE` (`^(?!-)(?!.*\.\.)[^\s~^:?*\[\\\x00-\x1f]+$`) and rejects `.lock`/`/` endings.

---

## 4. How MCP (`avcs-mcp`) Works

**MCP (Model Context Protocol)** is an open JSON-RPC protocol that lets AI coding tools (Antigravity, OpenCode, Claude Code, Codex) discover and call structured external tools directly instead of guessing shell commands.

### Transport & `stdout` Hygiene Rule

`avcs-mcp` uses **stdio transport** (`server.run("stdio")` in `mcp/avcs_mcp.py:147`):
- The AI tool spawns `avcs-mcp` as a child process.
- **`stdout` is exclusively reserved for JSON-RPC frames.** Any stray `print()` or info log written to `stdout` corrupts the JSON-RPC stream and crashes the MCP connection.
- Therefore `main()` configures `logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)`, and `cli/client.py` never prints to `stdout`. (`tests/test_mcp_stdio.py` explicitly guards this invariant.)

### How Tools Discover `avcs-mcp` Automatically

Running `avcs init --server <url> --project <id> --mcp claude_code,codex,opencode,antigravity` writes the expected config file for each tool (merging safely into existing JSON rather than overwriting other servers):

| Tool | Config File Written | How It Knows the Tool Name |
|---|---|---|
| **Antigravity** | `.agents/mcp_config.json` | `"env": {"AVCS_TOOL": "antigravity"}` |
| **OpenCode** | `opencode.json` | `"environment": {"AVCS_TOOL": "opencode"}` |
| **Claude Code** | `.mcp.json` | `"env": {"AVCS_TOOL": "claude_code"}` |
| **Codex CLI** | `.codex/config.toml` | `[mcp_servers.agentvcs.env] AVCS_TOOL = "codex"` |

> **Important practical detail:** Because each agent spawns `avcs-mcp` in the repository working tree (`cwd = repo root`), `avcs-mcp` reads `.avcs/config.yml` for `server_url` + `project`, reads `AVCS_TOKEN` (or `~/.avcs/credentials.json` from `avcs login`), and runs `git` against `AVCS_REPO` or `cwd` to auto-fill `branch` and `base_sha`. You **only** register once; multiple tools can share one repo root or work from separate clones/worktrees cleanly.

### Every Exposed MCP Primitive (`mcp/avcs_mcp.py`)

**8 Tools (`@server.tool()`):**
1. `get_ledger(project=None)` → `GET /ledger`: Active/stale/pending claims, recent contracts, decisions, recent events, and `unread_notices`.
2. `claim(paths, intent, task="", mode="exclusive")` → Expands globs locally (`expand_paths`), fills `branch` and `base_sha`, calls `POST /claims`.
3. `check(paths)` → `POST /claims/check`: Cheap read-only check returning `allowed`, `held_by`, `protected`, and `unread_notices` without creating a claim.
4. `declare_interface_change(old_symbol, kind, before, after, new_symbol=None)` → `POST /contracts`: Declares breaking/public changes before committing and triggers async blast-radius computation.
5. `inbox(mark_read=True)` → `GET /inbox`: Fetches unread notices (`contract_change`, `claim_overlap`, `claim_taken_over`, `approval`, `info`) and marks them read by default.
6. `release(claim_id, summary)` → `POST /claims/{id}/release`: Marks claim `done` with handoff summary and triggers claim-honesty scoring.
7. `log_decision(text)` → `POST /decisions`: Appends to the shared architectural decision log.
8. `get_brief(task, paths=None)` → `POST /brief`: Returns a deterministic Markdown situational summary (overlapping claims, neighboring claims in same directory, protected hits, your active claims, related contracts, unread notices, recent decisions).

**1 Prompt (`@server.prompt()`) & 1 Resource (`@server.resource()`):**
- `task_start(task, paths="")`: Combines `INSTRUCTIONS` + `get_brief(...)` as an attachable task-start prompt.
- `avcs://ledger`: Exposes the current ledger JSON as a readable MCP resource.

### Why `unread_notices` Is Piggybacked Everywhere

LLMs get deeply focused on editing code and frequently forget to poll `inbox()`. To solve this, `notice_service.unread_summary()` embeds `"unread_notices": [...]` (without marking them read) inside **every** agent response (`claim`, `check`, `heartbeat`, `release`, `declare_interface_change`, `get_ledger`, `verify`). The agent immediately sees pending `contract_change` or `claim_taken_over` warnings on its very next action.

---

## 5. How the CLI (`avcs`, `avcs-admin`) & Workspace Work

Not every environment supports MCP (e.g., CI runners, plain terminal scripts, or agents limited to bash). Every MCP operation has a 1-to-1 CLI command in `cli/main.py`:

```bash
avcs init --server http://127.0.0.1:8000 --project demo --mcp opencode,antigravity --pre-commit --sync
avcs login                         # Saves token to ~/.avcs/credentials.json (chmod 0600)
avcs status [--json]               # Ledger view
avcs claim "sample_app/*.py" -i "Refactor auth" [--shared] [--lease 1800]
avcs check sample_app/auth.py
avcs declare sample_app.auth.get_current_user --kind signature --before "..." --after "..." --new-symbol "..."
avcs inbox [--peek]
avcs release c_123456 -s "Migrated auth to Request"
avcs decide "Use Bearer prefix validation on all routes"
avcs brief sample_app/tasks.py -t "Add due dates"
avcs config push                   # Pushes .avcs/config.yml policies to server
avcs hooks install [--pre-commit] [--force]
avcs hooks uninstall
avcs webhook simulate --event push|merge|delete --branch feat-asha
avcs bootstrap                     # Creates demo humans + project in local DB
```

### Exit Codes Matter for Automation & Agents

- `0` — Success / Granted / Verify OK (or local hook server unreachable fail-soft)
- `1` — Error or `avcs verify` violation
- `3` (`EXIT_CONTESTED`) — Claim was **contested** (files exclusively held by another agent)
- `4` (`EXIT_NEEDS_APPROVAL`) — Claim hit **protected paths** (`pending_approval`)

### Local Glob Expansion & Path Resolution (`cli/workspace.py`)

The server **never compares glob-vs-glob** for claims (because checking whether `src/**/*.py` overlaps `**/auth/*.py` accurately is error-prone and ambiguous). Instead:
- **`expand_paths()`** runs client-side in `cli/workspace.py`:
  1. Converts OS separators (`\` → `/`) and makes absolute/cwd paths repo-relative via `to_repo_relative()` (rejecting files outside the repo).
  2. If the argument contains glob chars (`*?[`), matches against tracked + non-ignored repo files (`git ls-files --cached --others --exclude-standard`) using `pathspec.GitIgnoreSpec`. Errors if zero files match.
  3. If an existing local path is a directory, appends `/` so the server recognizes it as a directory prefix.
  4. Normalizes with `server.services.paths.normalize_path()`.

### Server Admin CLI (`avcs-admin` in `server/manage.py`)

Runs directly on the server machine against `AVCS_DB_PATH`:
- `avcs-admin add-human <name> [--admin]` / `rotate-token <name>` / `list-humans`
- `avcs-admin add-project <project_id> [--repo-url ...] [--default-branch ...] [--config .avcs/config.yml]` / `list-projects`

---

## 6. How Git Hooks & CI Verification (`avcs verify`) Work

This is the enforcement engine (`templates/hooks/*`, `cli/main.py:269-330`, `server/services/verify_service.py`, `action/action.yml`).

### 1. Local `pre-push` Hook (`templates/hooks/pre-push`)

When a developer or agent runs `git push`:
1. Git executes `.git/hooks/pre-push` and feeds **one line per ref being pushed** into `stdin`:
   ```text
   <local_ref> <local_sha> <remote_ref> <remote_sha>
   ```
2. The hook calls `exec "$AVCS" verify --hook pre-push`.
3. `push_ranges()` (`cli/workspace.py:241-260`) parses `stdin`:
   - Ignores branch deletions (`local_sha == ZERO_SHA`).
   - Extracts branch name from `refs/heads/<branch>`.
   - Determines comparison `base`:
     - If updating an existing remote branch (`remote_sha != ZERO_SHA` and commit exists locally), `base = remote_sha`.
     - Otherwise (new branch push), `base = git merge-base local_sha origin/<default_branch>` (falling back to `<default_branch>`).
   - Runs `changed_files(root, base, local_sha)` using **three-dot diff**: `git diff --name-only --no-renames <base>...<head>`.
4. **Why Three-Dot (`base...head`) Matters:**  
   If you merged or rebased `main` into your feature branch, two-dot `base..head` would falsely include commits authored by teammates on `main`! Three-dot `base...head` diffs from the **common ancestor (merge-base)** to `head`, showing **only the commits introduced by your branch**.
5. Calls `POST /verify` with `{project, branch, changed_files, ci: false}` (with a fast `HOOK_TIMEOUT = 2.0s`, and attaches `X-Agent-Id` so unread notices also print to `stderr`!).
6. **Fail-soft local policy:** If the server is unreachable or unconfigured locally (`soft_fail`), the hook prints a yellow warning to `stderr` and exits `0` so offline developers aren't stranded—**CI will still gate the PR**.

### 2. Optional Local `pre-commit` Hook (`templates/hooks/pre-commit`)

Installed via `avcs init --pre-commit` or `avcs hooks install --pre-commit`:
- Runs `avcs verify --staged`, which inspects `git diff --cached --name-only --no-renames` before a commit is even created. Same soft-fail if server is offline.

### 3. CI / Pull Request Hard Gate (`action/action.yml`)

Runs automatically in GitHub Actions on `pull_request` (requires `fetch-depth: 0` so merge-base works):
- Executes:
  ```bash
  avcs verify --ci --base "$BASE_SHA" --head "$HEAD_SHA" --branch "$HEAD_REF"
  ```
- Differences from local hooks:
  - `--ci` enables **hard-fail mode**: timeout increases to `30.0s`, and if the server is unreachable, missing config, or errors out, `avcs verify --ci` **exits `1`** and fails the PR check!
  - Uses `use_agent=not ci` (CI passes only the CI human's bearer token; no `X-Agent-Id` needed).

### What `verify_service.verify()` Checks Per Changed File

Inside a serialized transaction (`sweep` runs first so expired leases become `stale`):
1. Finds the claimant's own live claims by `(project_id, branch)`, preferring claims matching `caller.agent_id` if present.
2. For each changed file `f`:
   - **Rule 1 (`protected_unapproved` violation):** Matches a project `protected` pattern and the branch has **no `active` approved claim** covering `f` → **VIOLATION (blocked)**.
   - **Rule 2 (`active_cover` ok):** Covered by an explicit `active` claim (note: `inferred_shared` paths do *not* excuse edits, `p.mode != "inferred_shared"`!) → **OK**.
   - **Rule 3 (`stale_cover` warning):** Covered by an expired (`stale`) claim of this branch → **Warning** (allowed, urges renewal).
   - **Rule 4 (`held_by_other` violation):** Covered by an `active` **`exclusive`** claim belonging to *another* agent → **VIOLATION (blocked)** naming the holder, tool, and intent.
   - **Rule 5 (`undeclared_edit`):** Not claimed by this branch or anyone else → **VIOLATION** if `require_claim = true`, otherwise a **Warning**.
3. Emits `verify.passed` or `verify.failed` to the event log and returns `unread_notices`.

---

## 7. The Claim Engine, Path Normalization & Lease State Machine

### Path Normalization & Exact Overlap Predicate (`server/services/paths.py`)

A classic naïve bug is `a.startswith(b)`, which makes file `src/auth` falsely collide with `src/auth_utils.py`. AgentVCS eliminates this strictly:

1. **Normalization (`normalize_path`):**
   - Strips whitespace, replaces `\` with `/`.
   - Rejects empty strings, `>1024` chars, NUL bytes, leading `/` or drive letters (`C:\`), glob characters (`*?[ ]`), `..` segments, and repo root (`.` or `/`).
   - Collapses `.` and empty segments; keeps trailing `/` **if and only if** it is a directory prefix (`src/auth/` vs file `src/auth`).
2. **Overlap Predicate (`overlaps(a, b)`):**
   ```python
   def overlaps(a: str, b: str) -> bool:
       if a == b:
           return True
       if a.endswith("/") and b.startswith(a):
           return True
       if b.endswith("/") and a.startswith(b):
           return True
       return False
   ```
   - `overlaps("src/auth", "src/auth_utils.py")` → `False`!
   - `overlaps("src/auth/", "src/auth/jwt.py")` → `True`!
3. **Protected Pattern Matching (`protected_matches` in `project_service.py`):**
   - Supports both concrete paths/dirs (`.github/workflows/`, `db/schema.sql`) AND gitignore-style globs (`*.lock`, `db/**`) via `pathspec.GitIgnoreSpec`.
   - Even if an agent claims a parent folder like `.github/`, `pat.startswith(path)` catches that `.github/workflows/` sits underneath it and forces human approval!

### Guardrails Before Any Claim Is Written (`claim_service.py`)

- **Feature-branch guardrail:** Rejects (`400 BadRequest`) any claim where `branch` is empty/detached HEAD or equals `project.default_branch` (`main`), advising the agent to switch to a feature branch first.
- **Anti-squatting guardrail:** Rejects (`400 BadRequest`) any `exclusive` claim containing a top-level directory (e.g. `src/`, `p.count("/") == 1` when `disallow_top_level_dir_exclusive = true`) or more than `max_exclusive_files` (default `25`, max `500`).

### Claim Lifecycle & State Machine

```text
                       (no conflict, no protected match)
  POST /claims  -----------------------------------------------> [ active ]
       |                                                          |  |  ^
       | (exclusive conflict                                      |  |  | approve (re-checks overlaps!)
       |  with active claim)                                      |  |  +--- [ pending_approval ] <--- (protected path)
       v                                                          |  |              |
  [ contested ]  ---(admin POST /claims/{id}/force)---------------+  |              | (if overlap appeared before approve)
  (never blocks)   (displaced exclusive claims -> abandoned)         |              v
                                                                     |         [ contested ]
                   (lease_expires_at < now)                          v
       +-------------------------------------------------------- [ stale ]
       |                                                             |
       | release / PR merged webhook                                 | new claim on overlapping path
       v                                                             v
   [ done ]                                                   [ abandoned ]
                                                (or branch deleted / admin release / forced override)
```

### How Race Conditions Are Eliminated (`BEGIN IMMEDIATE` Transactions)

All three critical state transitions execute inside **`ctx.storage.write()`**, which issues SQLite's **`BEGIN IMMEDIATE`** right at connection start—guaranteeing only one writer at a time can read active claims and mutate claim state (zero TOCTOU races):

1. **Standard `claim()`:**
   - Runs `lease_service.sweep()` first (expiring old `active` claims to `stale`).
   - Analyzes overlaps against all `active` + `stale` claims of other agents:
     - **Exclusive vs Exclusive (`active`):** Persists a row with **`status = 'contested'`** (so it appears in the dashboard Conflict Feed with a one-click **Force Override** button, yet `contested` rows are ignored by future overlap checks!), emits `claim.contested`, and returns `conflicts` + `suggestion`.
     - **Protected paths matched:** Persists **`status = 'pending_approval'`**, emits `claim.approval_requested`, waits for admin approval.
     - **Clean (or overlapping only with `stale`):** `_abandon_stale_takeovers()` marks the expired stale claims `abandoned` and notifies their owners (`claim_taken_over`). If the same agent already has a non-forced live claim on the same branch, `_grant()` **merges paths idempotently** (`exclusive` beats `shared`) and emits `claim.renewed`; otherwise creates a new `active` claim and emits `claim.created`.
     - **Shared overlap warnings:** If Agent B claims `exclusive` over a path Agent A holds `shared`/`inferred_shared`, grants the claim *and* creates a `claim_overlap` notice for Agent A; conversely if claiming `shared` over someone else's `exclusive`, returns a `held_exclusive` warning (`granted_with_warnings`).
2. **Admin `approve(claim_id)` (`claim_service.py:373-423`):**
   - Inside `BEGIN IMMEDIATE`, sweeps expired leases and **re-runs the overlap check** against current live claims (because another agent may have claimed the file while approval sat pending!).
   - If now conflicted → rejects with `409 Conflict` and transitions the pending claim to `contested`.
   - Otherwise activates it (`approved_by`, refreshed lease), emits `claim.approved`, and sends an `approval` notice to the agent.
3. **Admin `force(claim_id)` (`claim_service.py:426-514`):**
   - Rejects with `403 Forbidden` if any path on the claim is `protected` (protected paths require `approve`, never `force`).
   - Inside `BEGIN IMMEDIATE`: sweeps leases, abandons any stale takeovers, transitions every displaced `active` exclusive claim to `abandoned`, sends each displaced owner a `claim_taken_over` notice, activates the contested claim with `forced_by`, notifies shared dependents (`_notify_shared_holders`), and emits `claim.forced`.

---

## 8. Interface Contracts, Blast Radius & Inferred Python Dependencies

### Interface Contracts (`server/services/contract_service.py`)

When an agent is about to change a function signature, REST route, DB schema, or config shape, it calls `declare_interface_change` (or `avcs declare`) **before** committing:
- Fields: `old_symbol` (existing pre-change symbol or file path currently in Git; aliases `target`, `symbol_or_path`), `new_symbol` (optional display name if renamed), `kind` (`signature | route | schema | config | other`), `before`, `after`, `branch`.
- **Why `old_symbol` vs `new_symbol`?** If you rename `get_current_user` → `get_session_user`, other files still reference the *old* name (`get_current_user`) in the repository mirror! Passing `old_symbol` guarantees blast radius locates existing callers, while `new_symbol` makes the dashboard & notice read `old -> new`.
- Saves the contract with `status = "proposed"`, emits `contract.declared`, and enqueues `"blast"` on `AnalysisWorker` (returning HTTP immediately without blocking the agent on mirror sync/AST parsing).
- Lifecycle progression (`mark_status` on webhooks): `proposed` → `committed` (on branch `push`) → `merged` (on PR merge).

### How Blast Radius Computation Works (`server/analysis/blast_radius.py`)

Given `project`, `contract.branch` (if pushed in mirror; otherwise falls back to `default_branch`), `target`, and `kind`:

1. **Case A — `kind == "route"`:** Extracts the URL path regex `/[^\s'"]*` and runs `git grep -F` (`fixed=True`, no word boundary) across the mirror tree (`method="grep_fixed_route"`).
2. **Case B — Target is a repo file or directory path (`path`):**
   - For `.py` files, derives possible import module names via `_module_names()` (e.g. `sample_app/auth.py` → `{"sample_app.auth", "auth"}`), runs `git grep -w` to shortlist candidate `.py` files, then parses each candidate with `ast.parse()` + `python_imports_module()` (checking `import x` and `from x import y`) so comments/docstrings don't cause false positives!
   - For non-`.py` files, runs `git grep -F` on basename.
3. **Case C — Target is a symbol name (e.g. `sample_app.auth.get_current_user`):**
   - `symbol_name()` strips module prefixes/arguments to extract the identifier `get_current_user`.
   - Candidate `.py` files from `git grep -w -F` are verified via `ast.parse()` + `python_uses_name()` (checks `ast.Name`, `ast.Attribute`, `ast.ImportFrom`, `ast.Import`).
   - Non-Python files (`:(exclude)*.py`) are scanned with `git grep -w -F` (`method="ast+grep"`).
4. **Mapping & Fan-Out (`contract_service.apply_blast`):**
   - Maps all referencing files against **all `active` claims** (both `exclusive` and `shared`/`inferred_shared`).
   - Splits files into **`agents`** (claimed by specific agents) and **`unclaimed_files`** (files calling the symbol that nobody has claimed—like `sample_app/tasks.py` when nobody claimed it yet!).
   - Saves `contract.blast`, emits `contract.affected`, and creates a `contract_change` notice in the inbox of every affected agent (except the author).
   - *Design honesty note:* The payload explicitly includes `"note": "Heuristic name matching: likely impact, not a guarantee."` because Python dynamic dispatch or string-based imports can't be 100% resolved statically.

### Implicit Python Dependency Inference (`worker.py:_deps`)

LLMs rarely remember to file explicit `shared` claims on files they import. Whenever an agent acquires an `exclusive` claim on a `.py` file or folder (`claim_service.py:237-238`), the server enqueues `"deps"`:
- Reads the claimed `.py` blobs from the mirror (claim branch or `default_branch`), walks `ast.Import` and `ast.ImportFrom` (handling relative imports `node.level > 0`), and resolves imports matching existing repo files (`foo.py` or `foo/__init__.py`).
- Appends them to `claim_paths` with `mode = "inferred_shared"`!
- Best-effort only: syntax errors or missing files never fail a claim. `inferred_shared` triggers `shared_dependents` overlap notices if another agent claims the dependency exclusively, while *not* counting against honesty/verify ownership of the caller.

---

## 9. Bare Git Mirror, Merge Forecast Matrix & Claim Honesty

### The Bare Git Mirror (`server/gitmirror.py`)

Stored on disk under `AVCS_MIRROR_DIR/<project_id>.git` (no working tree, just Git objects and refs).
- Protected per-project with a `threading.Lock` so concurrent webhooks, admin syncs, and timer ticks never corrupt `.git`.
- Enforces `fetch_interval = 10.0` seconds (unless `force=True` via webhook push or `/admin/sync`).

### Merge Forecast Matrix (`server/analysis/forecast.py`)

Every pair `(branch_a, branch_b)` of **pushed branches with active claims** is evaluated in the background:

1. Runs **`git merge-tree --write-tree --name-only -z --no-messages -- refs/heads/<a> refs/heads/<b>`** (requires Git ≥ 2.38, checked at server startup):
   - Performs an **in-memory 3-way merge simulation** inside the bare mirror without touching any files or needing a working checkout!
   - **Exit `0` (Git can auto-merge cleanly):** Finds `base = merge-base(A, B)` and compares `diff(base..A) ∩ diff(base..B)`:
     - Empty intersection → **`clean`** (green)
     - Non-empty intersection → **`same_file_clean`** (amber — no textual conflict, *yet* both branches edited the same file, meaning semantic risk!)
   - **Exit `1` (True merge conflict):** Parses null-separated stdout before `\x00\x00` (`parts[1:]`) to extract exact conflicted file paths → **`conflict`** (red).
   - **Missing branch / Git < 2.38 / timeout / error** → **`unknown`**.
2. Throttled by `Throttle(settings.forecast_throttle_seconds)` (`3.0s`) during periodic refreshes; immediate (`throttle=None`) on `push` webhooks and `POST /admin/sync`.
3. Emits `forecast.updated` only when result or file list actually changes.

### Claim-Honesty Scoring (`server/analysis/honesty.py`)

Measures **ledger precision**, not code quality:
- Triggered on claim `release()`, webhook `push`, PR merge, `refresh`, and `POST /admin/sync`.
- Computes `touched` files on the claim's branch using **three-dot diff** (`default_branch...branch`) while the branch is unmerged and ahead of `default_branch` (so merges/rebases from `main` don't distort it!), falling back to `base_sha..branch` after PR merge.
- Excludes `inferred_shared` from `claimed`, then computes:
  $$\text{undeclared} = \{ f \in \text{touched} \mid \neg \exists c \in \text{claimed}: \text{covers}(c, f) \}$$
  $$\text{precision} = 1.0 \text{ if } |\text{touched}| = 0 \text{ else } \frac{|\text{touched}| - |\text{undeclared}|}{|\text{touched}|}$$
- Stores record in `honesty` table, averages last 10 records per agent (`agent_score`), and emits **`drift.detected`** whenever new undeclared files appear.

---

## 10. Storage Engine (SQLite WAL), Event Sourcing & Background Worker

### Why SQLite in WAL Mode (`server/storage/sqlite_repo.py`)

- **Configuration on every connection:**
  - `PRAGMA journal_mode = WAL` (Write-Ahead Logging: multiple concurrent readers never block the single writer, and SSE/API reads never contend with short commits)
  - `PRAGMA busy_timeout = 15000` (waits up to 15s on write lock contention instead of failing immediately with `database is locked`)
  - `PRAGMA foreign_keys = ON` & `PRAGMA synchronous = NORMAL`
- **Concurrency Golden Rule:** All slow I/O (Git subprocesses, mirror cloning, AST scanning, network calls) runs **outside** any database transaction. `ctx.storage.write()` holds **`BEGIN IMMEDIATE`** strictly for sub-millisecond in-memory/SQLite state checks and updates.
- **FastAPI Event-Loop Safety:** All SQLite-backed FastAPI endpoints are synchronous `def` routes so FastAPI executes them in its worker threadpool rather than stalling the `asyncio` event loop; async endpoints (`github_webhook`, `event_stream`) offload blocking DB/service work via `asyncio.to_thread`.

### Database Schema (11 Tables in `001_initial.sql` + `002_contract_new_symbol.sql`)

| Table | Purpose | Key Columns / Indexes |
|---|---|---|
| `humans` | Developer & admin identities | `id`, `name`, `token_hash` (SHA-256), `is_admin` |
| `projects` | Tracked repositories & policy JSON | `id`, `repo_url`, `default_branch`, `config_json` |
| `agents` | Tool sessions per human & project | `UNIQUE(project_id, human_id, tool, label)`, `last_seen` |
| `claims` | Claim state rows | `status`, `branch`, `base_sha`, `intent`, `lease_expires_at`, `forced_by`, `approved_by`; `idx_claims_project_status` |
| `claim_paths` | Paths belonging to each claim | `(claim_id, path)` PK, `mode` (`exclusive` \| `shared` \| `inferred_shared`), `ON DELETE CASCADE` |
| `contracts` | Declared interface changes + blast JSON | `target` (old symbol/path), `new_symbol`, `kind`, `before_text`, `after_text`, `status`, `blast_json` |
| `notices` | Inbox messages queued for agents | `to_agent`, `kind`, `payload_json`, `read_at`; `idx_notices_to_unread` |
| `decisions` | Append-only architectural notes | `text`, `agent_id`, `human_id` |
| `path_policies` | Protected paths & globs | `(project_id, pattern)` PK, `policy='protected'` |
| `honesty` | Per-claim precision vs touched files | `claim_id` PK, `claimed_json`, `touched_json`, `undeclared_json`, `precision` |
| `forecasts` | Cached branch-pair `merge-tree` results | `(project_id, branch_a, branch_b)` PK, `result`, `files_json` |
| `events` | Monotonic append-only audit stream | `seq INTEGER PRIMARY KEY AUTOINCREMENT`, `type`, `payload_json`; `idx_events_project_seq` |

### Background `AnalysisWorker` (`server/analysis/worker.py`)

- Daemon thread (`avcs-analysis`) consuming a FIFO `queue.Queue` (`blast`, `push`, `honesty`, `deps`, `refresh`).
- While queue is idle, checks every `1.0s` whether `mirror_refresh_seconds` (`60s`) has elapsed and runs `"refresh"` across all projects with `repo_url`.
- Failures inside worker jobs are caught and logged without ever crashing claims or blocking client API calls. (In tests, `inline_analysis=True` runs jobs synchronously without spawning threads.)

---

## 11. GitHub Webhooks & Real-Time SSE Dashboard

### GitHub Webhook Integration (`server/api/webhooks.py`, `server/services/webhook_service.py`)

- Route: `POST /webhooks/github` (exempt from human Bearer auth; verified strictly by HMAC-SHA256 signature `X-Hub-Signature-256` against `AVCS_WEBHOOK_SECRET`, max body 5 MB).
- `_repo_key()` normalizes HTTPS, SSH (`git@github.com:org/repo.git`), `.git` suffixes, and local filesystem URLs so GitHub's payload URL matches `project.repo_url`.
- **Handled Events:**
  - `ping` → returns matched project IDs.
  - `push` (`deleted: false`) → emits `webhook.push`, advances branch contracts to `committed`, enqueues `"push"` (forces mirror fetch, updates forecast matrix involving that branch, recomputes honesty).
  - `push` (`deleted: true`) or `delete` (`ref_type: branch`) → transitions active claims on deleted branch to `abandoned`, emits `claim.abandoned`, notifies owners.
  - `pull_request` (`action: closed`, `merged: true`) → verifies `_same_repository()` (ignores forks whose branch name happens to match!), closes branch active/stale claims as `done`, advances contracts to `merged`, enqueues `honesty` and full `refresh`.
- **Local Dry-Run Simulator:** `avcs webhook simulate --event push|merge|delete --branch <name>` signs and sends synthetic GitHub webhook payloads for offline demos/testing without ngrok or public tunnels.

### Event-Sourced Real-Time Dashboard (`sse.py`, `reducer.js`, `app.js`, `dashboard.html`)

Instead of separate WebSocket snapshots + manual DOM sync, the dashboard is **purely event-sourced**:

1. **Initial Load:** `app.js` fetches history in chunks via `GET /events?project=...&since=0&limit=5000` and passes each event through `AVCSReducer.reduce(state, event)`.
2. **Live SSE Stream (`server/sse.py`):** Opens `EventSource('/stream?project=...&since=<last_seq>')`.
   - Polls SQLite every `0.5s` (`BATCH = 200`) in a worker thread (`asyncio.to_thread`), emitting SSE frames `id: <seq>\nevent: <type>\ndata: <json>\n\n`.
   - Emits `: keepalive\n\n` every `15s` so proxies don't drop idle connections, and `retry: 2000`.
   - Browser reconnects send `Last-Event-ID` automatically; `AVCSReducer.reduce` ignores `e.seq <= state.seq`, making reconnects strictly idempotent.
3. **Time-Travel Replay Bar (`AVCSReducer.replay`):** Dragging the replay scrubber computes `AVCSReducer.replay(events, replayIndex)` from `initialState()` using the **exact same reducer function**—guaranteeing 100% consistency between live state and historical replay.
4. **Interactive Visualizations & Admin Controls (`app.js` / `dashboard.html`):**
   - **Agents panel:** Honesty score badge, active claim count, recent undeclared files, unread notice count, and inline **Send Notice** drawer (`POST /agents/{id}/notice`).
   - **Active Claims & Conflict Feed:** Live lease countdown timers (`m:ss`), plus admin one-click **Approve**, **Release**, and **Force Override** buttons.
   - **Policy Drawer & Sync Mirror Button:** Edit `require_claim`, `disallow_top_level_dir_exclusive`, `max_exclusive_paths`, and `protected` patterns live (`PUT /projects/{id}/policies`), or trigger immediate mirror fetch + forecast (`POST /admin/sync`).
   - **Blast Radius Graph:** Rendered via **Cytoscape.js** (`breadthfirst` DAG from diamond Contract node → File/Unclaimed File nodes → Affected Agent nodes).
   - **Merge Forecast Matrix:** Branch × Branch grid (`clean`, `same_file_clean`, `conflict`, `unknown`).

---

## 12. End-to-End Request Trace, Demo & Benchmark

### Step-by-Step Multi-Agent Workflow Trace (matching `demo/scenario.md`)

1. **Setup:** Asha connects Antigravity (`feat-asha`) and Ben connects OpenCode (`feat-ben`). Each calls `get_ledger` → auto-registers via `POST /agents/session` and caches `X-Agent-Id` in `.avcs/session.json`.
2. **Claiming:** Asha calls `claim(["sample_app/auth.py", "sample_app/user.py"], intent="Refactor get_current_user to Request")`.
   - `BEGIN IMMEDIATE` checks overlaps → none → writes `active` claim `c_...`, emits `claim.created`, enqueues `deps` job (`_deps` reads mirror and attaches `sample_app/models.py` as `inferred_shared`).
3. **Collision Prevented:** Ben calls `claim(["sample_app/auth.py"], intent="Add token check")`.
   - Server spots overlap with Asha's `active` exclusive claim → writes `status='contested'`, emits `claim.contested`, returns `"status": "contested"`, `claim_id` (so Admin UI shows Force Override), and Asha's details.
   - Ben stops, pivots cleanly to `claim(["sample_app/tasks.py"], mode="exclusive")` + `claim(["sample_app/auth.py"], mode="shared")`.
4. **Contract & Blast Radius:** Asha updates `get_current_user` and calls `declare_interface_change(old_symbol="sample_app.auth.get_current_user", new_symbol="get_current_user", kind="signature", before="get_current_user(token: str) -> User", after="get_current_user(request: Request) -> User")` before committing.
   - Server emits `contract.declared` and runs `blast`: `ast` + `git grep` finds `sample_app/user.py` and `sample_app/tasks.py`.
   - `apply_blast` puts a `contract_change` notice in Ben's inbox (`tasks.py` is claimed by Ben!) and draws the Cytoscape graph.
   - On Ben's next tool call (`unread_notices`), Ben sees Asha's signature change notice and updates `tasks.py` against `Request` *before* pushing!
5. **Rule-Breaker Blocked:** Cara claims only `README.md`, also edits `sample_app/auth.py` on her branch, and pushes.
   - `pre-push` hook runs `avcs verify --hook pre-push` → `POST /verify` sees `sample_app/auth.py` is exclusively held by `asha` → blocks Cara's push (`exit 1`) and emits `verify.failed`. (And if `--no-verify` bypassed it locally, GitHub Action `avcs verify --ci` blocks the PR.)
6. **Integration & Score:** Asha pushes and merges PR → webhook closes Asha's & Ben's claims as `done`, advances contract to `merged`, computes honesty (`1.0` if only claimed files were touched), and tests pass cleanly.

### Demo & Observed A/B Benchmark (`bench/results/benchmark-20261208T170833Z.md`)

Running `python demo/scripted_agents.py --bootstrap --pause 3` or `python bench/run_benchmark.py --runs 5` reproduces this exact workload **without** vs **with** AgentVCS on deterministic scripted agents against a local bare Git remote:

| Metric (5 scripted runs) | Without AgentVCS | With AgentVCS |
|---|---|---|
| `merge_conflicts` | `1` (every run) | **`0`** (every run) |
| `work_at_risk_files` | `1` | **`0`** |
| `tests_green` | **`0/5`** | **`5/5`** |
| `collisions_prevented` | `0` | **`1`** |
| `notices_delivered` | `0` | **`1`** |
| `verify_blocks` | `0` | **`1`** |
| `fixups_needed` | `2` | **`0`** |

*(Caveat explicitly noted in the benchmark module: agents are deterministic scripts illustrating the mechanism end-to-end, not live LLM behavioral measurements.)*

---

## 13. Review & Architecture Q&A

**Q1: Why not just use Git file locking (like Git LFS locks)?**  
Git LFS locks are binary file locks without *intent*, *leases/auto-expiry*, *shared vs inferred dependencies*, *semantic interface contracts*, *blast-radius notices*, *merge conflict forecasting across branches*, or *honesty drift tracking*. AgentVCS is built specifically for multi-agent workflow coordination.

**Q2: What happens if a developer runs two different AI agents simultaneously on the same machine?**  
Bearer tokens identify the human, while `X-Agent-Id` identifies each distinct `(project, human, tool, label)` session. Both tools register their own `agent_id`, cache it separately by key inside `.avcs/session.json`, receive independent inbox notices, and compete cleanly on the claim engine just like two teammates.

**Q3: What if an AI agent crashes or closes its laptop mid-task while holding an exclusive lock?**  
Claims have time-bounded leases (default `1800s` = 30 min), implicitly renewed only while the agent actively makes calls (`touch_agent`). Once `lease_expires_at < now`, `lease_service.sweep()` marks the claim `stale`. Stale claims no longer block others—the next overlapping claim automatically transitions them to `abandoned` and notifies the original agent.

**Q4: Doesn't `avcs verify` blame an agent when they rebase or merge `main` into their feature branch?**  
No. Both local CLI verification (`cli/workspace.py:232`) and server-side honesty calculation (`honesty.py:32`) use **three-dot diffs** (`base...head`), which compute files modified since the common merge-base ancestor—ignoring unrelated commits pulled in from `main`.

**Q5: How accurate is Blast Radius? Could it miss dynamic calls or give false positives?**  
Blast radius combines `git grep -w` candidate filtering with Python `ast` symbol/import checks (`ast.Name`, `ast.Attribute`, `ast.Import`, `ast.ImportFrom`) and fixed-string grepping for routes/non-Python files. It avoids comment false positives without ever executing repo code, though dynamic reflection/eval calls aren't statically visible—which is why results are explicitly labeled as *"likely impact, not a guarantee."*

**Q6: Why SQLite instead of Postgres?**  
Zero operational setup (runs out-of-the-box for any developer or small team via `avcs-server` or a single Docker volume), while **WAL mode + `busy_timeout=15000` + `BEGIN IMMEDIATE`** gives strict serialized writes for atomic claim transactions and lock-free concurrent reads for SSE/dashboard queries. Meanwhile, `server/storage/interfaces.py` abstracts every repository behind `UnitOfWork` / `Storage` ABCs if Postgres is ever needed later.

**Q7: Why store an append-only `events` table when we already have normalized state tables (`claims`, `contracts`, etc.)?**  
Current tables answer fast synchronous queries (`POST /claims`, `POST /verify`, `GET /ledger`), while the monotonic `events` table (`seq`) gives you **real-time SSE streaming**, seamless **`Last-Event-ID` reconnects**, **complete audit history**, and the **dashboard Replay Bar** driven by one pure `AVCSReducer.reduce()` function.
