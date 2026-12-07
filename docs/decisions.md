# Decisions and interpretations

The README is the source of truth. This file records every default I chose where the README was
silent or ambiguous, and every place where the implementation adds to or departs from it, with the
reason. Section numbers refer to the README.

## Defaults taken from §19 (unchanged)

| Decision | What was built |
|---|---|
| Dashboard stack | Jinja2 + Alpine.js + Cytoscape.js from a CDN, with no JS build step. **htmx is not used** (see below). |
| Contested behavior | The agent stops. An admin may force a contested attempt, but not on protected paths. |
| Claim granularity | Files and directory prefixes (`dir/`) only. |
| Default lease | 1800 s, renewed by any authenticated agent call. |
| `require_claim` | `false` by default. Set it per project through the server config (see "Project config"). |
| Notification model | Pull only (`inbox`, `get_brief`). |
| Storage | SQLite (WAL) behind repository interfaces (`server/storage/interfaces.py`). |
| LLM usage | None. The brief is rule-based. No optional LLM flag was added, because it is not needed for any acceptance criterion. |

## Data model (§10)

- **Columns added:**
  - `claims.lease_seconds`: remembers the lease each claim was granted, so heartbeats renew by the same amount.
  - `claims.approved_by`: who approved a protected claim.
  - `contracts.branch`: blast radius is computed at the contract's branch head (§7.2), so the branch must be stored.
- **`humans.name` is UNIQUE.** Admin commands address humans by name (`rotate-token asha`).
- **The schema lives in `server/storage/migrations/001_initial.sql`.** The applied version is tracked with `PRAGMA user_version`.
- **Every write runs inside `BEGIN IMMEDIATE`.** This applies to the whole unit of work, not only claims, so claim arbitration is serialized (§6.4). Reads use plain transactions.
- **Timestamps are UTC ISO-8601 with microseconds and a `Z` suffix**, in one fixed format, so they compare correctly as strings.

## Claim engine (§6)

- **Idempotent re-claim (§6.4 rules).** When an agent claims again on the same branch, the paths merge into its existing active or stale claim on that branch, and the lease is extended. An exclusive mode is never downgraded to shared by a later claim. A different branch gets a separate claim.
- **Stale claims.** The expire sweep runs at the start of every claim, check, verify and ledger call. A stale claim that overlaps a new claim is marked `abandoned`, and its owner gets a `claim_taken_over` notice. A stale claim with no overlap stays visible as `stale`.
- **Protected patterns with no approval.** A `pending_approval` claim row is written with `claim.approval_requested`. On approve, overlaps are re-checked at approval time. If an exclusive holder appeared meanwhile, the pending claim is transitioned to `status = 'contested'` and committed, and approval returns 409.
- **Contested claims and `force`.** Contested attempts are persisted in `claims` (`status = 'contested'`) and `claim_paths`, are ignored by active overlap checks, and return `claim_id` (also echoed as `attempt_id`). `POST /claims/{id}/force` transitions displaced overlapping `active` exclusive claims to `abandoned` (emitting `claim.abandoned` and `claim_taken_over` notices), then activates the contested claim with `forced_by` and a refreshed lease.
  - Forcing twice returns the same claim (`already: true`).
  - Protected paths can never be forced (403).
- **Default-branch and anti-squatting guardrails.** `claim()` rejects requests with HTTP 400 when `branch` is empty/detached or equals `default_branch`, and rejects `exclusive` claims on single-segment top-level directories (e.g. `src/`) or exceeding `max_exclusive_files` (default 25).
- **Best-effort implicit Python dependencies.** On an `exclusive` claim with Python files, the analysis worker inspects local imports via `ast` in the mirror (outside any SQLite transaction) and attaches `inferred_shared` paths so contract/overlap notices reach dependents without altering explicit claim coverage in `verify` or `honesty`.
- **Releasing another agent's claim.** This is admin-only (§16) and also works on stale claims ("release a stale claim", §12). The claim is marked `abandoned`, not `done`, because its owner wrote no handoff summary.
- **Heartbeats.** Any request that names the agent (the `X-AVCS-Agent` header) counts as a heartbeat. A `claim.renewed` event is written only when the expiry moves forward by at least 60 s, so polling `inbox` does not flood the event log.
- **Lease bounds.** A requested `lease_seconds` must be between 30 s and 7 days. Anything else is rejected with 422.

## Identity and auth (§9, §16)

- **Tokens.** One bearer token per human, created by `avcs-admin`. Only its SHA-256 hash is stored. Tokens are random 32-byte URL-safe strings, so a fast hash is enough (no password hashing needed).
- **Agent sessions.** `POST /agents/session` upserts an agent on (project, human, tool, label) and returns `agent_id`. Agent-scoped calls send `X-Agent-Id: <agent_id>` (legacy `X-AVCS-Agent` is also accepted as an alias), and the server checks that the agent belongs to the token's human (403 otherwise). Clients cache `agent_id` in `.avcs/session.json` (added to `.gitignore` by `avcs init`), keyed by server/project/tool/label/token-tag.
  - `agent.session` events are throttled to one per agent per 10 minutes.
- **`tool` is a free-form slug.** The server does not reference any specific tool (§3 principle 9). The clients send `AVCS_TOOL`, which defaults to `custom`.
- **`label` defaults to the current branch name.** One human can run several agents of the same tool on different branches. Override it with `AVCS_AGENT_LABEL`.
- **Dashboard login.** The dashboard uses the same personal token. It is posted once to `POST /login` and stored in an HttpOnly, SameSite=Strict cookie, which is Secure when `AVCS_COOKIE_SECURE=true`. The JSON endpoints accept either the bearer header or that cookie.
  - Cookie-authenticated POSTs must also send `X-AVCS-CSRF: 1`, or they get a 403. The reason: SameSite=Strict still sends the cookie from other origins on the same site, such as another port on the same host, while a cross-origin page cannot add a custom header without a CORS preflight, which this app never allows. Bearer-token clients do not need the header.
  - This was added during the final review.
- **Admin commands.** `avcs-admin` is a local command on the server machine that works directly on the database. It is not an HTTP endpoint, so there is no remote way to create humans.

## Project config (§13.1)

- **Syncing `.avcs/config.yml` policies.** Policies can be configured via `avcs-admin add-project --config` or pushed via `PUT /projects/{id}/policies` (`avcs init --sync` / `avcs config push`, open to any authenticated project human for self-serve setup).
- **Protected patterns support concrete paths and gitignore globs** via `pathspec` (`GitIgnoreSpec`) on the server, and directory claims that are parent prefixes of protected paths (e.g. `.github/` over `.github/workflows/`) also require approval.

## Interface contracts and blast radius (§7)

- **Rename blindspot (`old_symbol` / `new_symbol`).** `declare_interface_change` uses `old_symbol` (with `target`/`symbol_or_path` aliases on REST) for the pre-change name so mirror scans find callers even after renaming, plus optional `new_symbol` for notices and UI display.
- **Piggybacked `unread_notices`.** All agent responses include `unread_notices` without marking them read; `avcs verify` prints a warning banner to `stderr` when unread notices exist.

- **Symbol lookup.** For a dotted symbol `a.b.func` the name is the last segment, `func`.
  - Python files are counted if `ast` shows that they import or use the name.
  - Non-Python files go through `git grep -w -F`.
- **Path targets.** When the target is a file or directory that exists at the ref:
  - Python files that import that module are listed.
  - Other files that mention the file's module name word-for-word are listed.
  - The target files themselves are excluded.
- **Route targets.** For `kind=route`, the route string is searched literally.
- **Contract status.**
  - `committed`: a webhook push of the contract's branch.
  - `merged`: a merged PR from that branch.
- **Blast radius runs in the analysis worker** once, when the contract is declared.
  - It runs at the branch head when that branch is in the mirror, and otherwise at the default branch (§7.2).
  - The graph is stored in `contracts.blast_json`.
  - The UI calls it "likely impact".
  - It is not recomputed on later pushes; declare again to refresh it.

## Merge forecast and honesty (§11)

- **Forecast inputs.** It covers only branches that have active claims and exist in the mirror.
  - `same_file_clean` uses the merge base of the two branches, which is what a merge would use. It does not use each claim's `base_sha`.
  - A push webhook recomputes only the pairs that involve the pushed branch, without delay.
  - The refresh timer (`AVCS_MIRROR_REFRESH_SECONDS`) recomputes all pairs. The timer is throttled to one computation per pair per `AVCS_FORECAST_THROTTLE_SECONDS` (default 3).
  - `forecast.updated` is emitted only when a result changes.
- **The forecast matrix lists every branch with an active claim.** Pairs not yet pushed are grey, and the UI states that only pushed branches are forecast.
- **Honesty scope.** "Touched" means the files changed on the branch using three-dot merge-base diff (`default_branch...branch`) in the mirror, so merging or rebasing `main` into a feature branch does not blame the agent for teammates' commits.
  - Falls back to `base_sha..branch` only when `branch == default_branch` or `default_branch` merge-base is unavailable.
  - The score is computed on push, on release, on the refresh timer, and via `POST /admin/sync`.
  - Precision is per claim (ignoring `inferred_shared` paths).
  - The agent score is the mean over the agent's last 10 scored claims.
  - The UI words it as ledger accuracy, never as a verdict.

## Enforcement (§8)

- **`avcs verify` diffs** with `git diff --name-only base...head` (three dots), so commits that arrived on the base branch are not blamed on this branch.
  - In a hook, the ranges come from the pre-push stdin lines.
  - With `--staged`, the staged files are used.
  - Otherwise it diffs against the merge base with the default branch.
- **Changed files are sent to the server; file contents are not.** The server decides, using the claims of the pushing branch. A stale own claim yields a warning, not a violation.
- **Local timeout.** The local client waits at most 2 s for the server. On timeout or no answer it prints a warning and exits 0 (fail soft). With `--ci`, any server problem exits 1 (fail hard).
- **Hooks.** `avcs hooks install` writes `pre-push` (and `pre-commit` with `--pre-commit`). It refuses to overwrite a hook it did not write unless `--force` is given.
- **Webhooks.** Unsigned or mismatched requests are rejected with 401. When `AVCS_WEBHOOK_SECRET` is empty, every request is rejected with 503. Bodies over 5 MiB are rejected with 413 before any parsing.
  - The repository is matched to projects by its `clone_url`, `ssh_url`, `html_url` or `full_name`, compared to `projects.repo_url` after normalizing case, `.git`, scheme and `git@host:` forms.
  - A PR merge closes claims on the PR's head branch (status `done`) and marks that branch's contracts as `merged`.
  - A merged PR whose head is in another repository (a fork, or a deleted fork) is ignored, because its branch name says nothing about this repository's claims. This was added during the final review.
  - A branch delete (a `delete` event, or a `push` with `deleted: true`) abandons the active claims on that branch, and their owners get a notice.
  - A merge closes both active and stale claims.

## Repo mirror and server safety (§4.1, §16)

- **The mirror.** It is a bare `git clone --mirror`, refreshed with `git remote update --prune`.
  - Every git call disables hooks (`core.hooksPath` set to the null device), sets `protocol.ext.allow=never`, has a timeout and gets no terminal prompt.
  - Branch names are checked against a strict pattern before they are used in git arguments.
- **No repository code is ever executed**, and no source is stored in the database. The mirror is a cache of the repo the operator configured.
- **Minimum Git is 2.38**, for `git merge-tree --write-tree`. Development used Git 2.51.0. With an older Git, forecasts report `unknown`.

## API additions (§9.2)

These endpoints exist in addition to the README's list. All of them are thin wrappers over the services:

| Endpoint | Why |
|---|---|
| `POST /brief` | `get_brief` needs a REST route, because the MCP shim only talks REST. |
| `GET /projects` | Lets the dashboard and the CLI list projects. |
| `GET /login`, `POST /login`, `POST /logout`, `GET /` | Dashboard pages and cookie login. |

`GET /ledger` also returns stale and `pending_approval` claims, `protected`, `require_claim` and `default_branch`. The dashboard and the brief need them.

## Module layout additions (§13)

| Added module | Purpose |
|---|---|
| `server/api/agents.py`, `ledger.py`, `verify.py`, `dashboard.py`, `deps.py` | Route groups the README lists as endpoints but not as files. `deps.py` holds the shared auth dependencies. |
| `server/services/agent_service.py`, `auth_service.py`, `ledger_service.py`, `project_service.py`, `webhook_service.py`, `common.py`, `paths.py` | Logic for the endpoints above, kept out of the route handlers (§4.1). |
| `server/manage.py` | The `avcs-admin` command (humans, tokens, projects). |
| `server/resources.py` | Finds `web/` and `templates/` in a checkout or an installed wheel. |
| `server/models/api.py`, `server/models/events.py` | Request/response schemas and per-event payload schemas. |
| `cli/workspace.py` | Config, credentials, Git helpers and glob expansion, shared by the CLI and the MCP shim. |
| `templates/mcp/*`, `templates/workflows/agentvcs.yml` | MCP config snippets per tool, and the PR workflow written by `avcs init --ci-workflow`. |
| `demo/sample_app/app.py`, `demo/sample_app/tests/` | The FastAPI routes and tests of the demo app (§15 needs "tests/"). |
| `Dockerfile`, `.dockerignore`, `.gitignore` | §5 asks for a single Docker image; the README layout omits the Dockerfile. |

- **`mcp/` has no `__init__.py`.** The wheel installs `avcs_mcp.py` as a top-level module, because a package named `mcp` would shadow the official MCP SDK.
- **In the wheel, `web/` and `templates/` are installed as `agentvcs_data/`.**
- **`server` and `cli` are installed as top-level packages, as §13 lays them out.** These are generic names, so install AgentVCS in its own virtual environment.

## Dashboard (§12)

- **htmx is not used.** Every view is driven by the event log through one JavaScript reducer (`web/static/reducer.js`), and the live view and replay must share that reducer (§11.3). Server-rendered htmx fragments would duplicate the state logic. Alpine.js renders reducer state.
- **The heatmap is built from claimed paths**, not the full file tree, because the server holds no source (§3). Directory claims show as folders.
- **Replay** fetches `/events?since=0` and folds events up to the scrubbed sequence number with the same reducer. While replaying, the agent cards show only data derived from events.
- **The SSE stream** polls the event table every 0.5 s and sends a keep-alive comment every 15 s. It resumes from `Last-Event-ID`, or from `?since=`.

## MCP (§9.1)

- **SDK.** Built on the official MCP Python SDK v2 (`mcp.server.mcpserver.MCPServer`, stdio).
- **Tools** match §9.1. `claim` and `declare_interface_change` auto-fill the branch and `base_sha` from the working tree.
- **Errors** are raised as MCP tool errors, so the agent sees the message.
- **Also exposed:** a `task_start` prompt and an `avcs://ledger` resource.

## Benchmark and demo (§15)

- **Three scripted agents, not four.** §15.1 asks for four agents; the scripted scenario uses three (Asha/codex, Ben/claude_code, Cara/opencode) because the demo story has three roles. This is stated in the benchmark limitations.
- **Fewer metrics.** "Time to a green build" is replaced by a count of manual fix-ups, as explained in the benchmark output. "Files overwritten or lost" is reported as `work_at_risk_files`.
- **GitHub is simulated** in the scripted scenario by a local bare repository and correctly signed webhook requests.
- **Forecast step.** §15 step 6 says "the forecast matrix shows green". In the scripted run, Asha × Ben is green and Cara's rule-breaking branch shows red against Asha's.

## Environment used for verification

- Python 3.13.5 on Windows 11, and Git 2.51.0.
- `pyproject.toml` requires Python ≥ 3.12, as §5 asks. **Python 3.12 itself was not tested.**
- Docker is not installed on the development machine, so the image was not built.
