# Multi-Computer Internet Deployment Guide

AgentVCS runs as a single-process FastAPI + SQLite (WAL) + in-process `AnalysisWorker` server (`replicas: 1`). This guide covers deploying it on **Fly.io** for multi-computer use over HTTPS, plus a **Tailscale Funnel** zero-cloud fallback.

---

## Option A: Fly.io Single-Node Deployment (Recommended)

### 1. Provision and Deploy (`--ha=false` enforces 1 Machine)

From the AgentVCS repository root:

```bash
# 1. Create the Fly app using fly.toml (adjust app name / region if needed)
fly launch --no-deploy

# 2. Create the persistent 1 GB volume for SQLite + bare Git mirrors
fly volumes create avcs_data --size 1 --region sin

# 3. Set required secrets (never commit these)
fly secrets set AVCS_WEBHOOK_SECRET="$(openssl rand -hex 32)"

# Optional: if your demo GitHub repository is private, grant read-only clone access
# via a fine-grained PAT (docker-entrypoint.sh configures git url.insteadOf globally):
# fly secrets set GITHUB_TOKEN="github_pat_..."

# 4. Deploy strictly as a single machine (SQLite requires replicas = 1)
fly deploy --ha=false
```

Verify the live HTTPS endpoint:

```bash
curl -fsS https://agentvcs-demo.fly.dev/healthz
```

### 2. Seed Demo Users, Project & Protected Paths

Run the idempotent setup script inside the running Fly machine:

```bash
fly ssh console -C "/app/scripts/setup_demo.sh --project demo --repo-url https://github.com/<org>/<demo-repo>.git"
```

This creates/updates:
- Project `demo` with protected policies (`auth/**`, `migrations/**`, `.github/workflows/`)
- Tokens for `admin`, `laptop-a`, `laptop-b`, and `ci-bot`
- Copy-pasteable `avcs login` commands for each participant

To wipe and re-seed cleanly before a stage demo:

```bash
fly ssh console -C "/app/scripts/setup_demo.sh --reset --project demo --repo-url https://github.com/<org>/<demo-repo>.git"
```

---

## GitHub Integration (Webhooks & Actions)

### 1. GitHub Webhook (`/webhooks/github`)

In your target GitHub repository, go to **Settings → Webhooks → Add webhook**:
- **Payload URL:** `https://agentvcs-demo.fly.dev/webhooks/github`
- **Content type:** `application/json`
- **Secret:** the exact `AVCS_WEBHOOK_SECRET` value set on Fly.io
- **Events:** select **Let me select individual events** and enable:
  - **Pushes**
  - **Pull requests**
  - **Branch or tag deletion** (`delete`)

### 2. GitHub Actions PR Gate (`avcs verify --ci`)

In your target repository, initialize the workflow file once:

```bash
avcs init --server https://agentvcs-demo.fly.dev --project demo --ci-workflow
```

Then in GitHub **Settings → Secrets and variables → Actions**:
- **Variables → New repository variable:** `AVCS_SERVER_URL` = `https://agentvcs-demo.fly.dev`
- **Secrets → New repository secret:** `AVCS_TOKEN` = `<ci-bot token from setup_demo.sh>`

---

## Teammate Laptop Onboarding

On **each** developer's laptop (PC A and PC B):

1. **Install the `agentvcs` client** (Python 3.12+ and Git 2.38+):
   ```bash
   git clone https://github.com/ReallyHarsh/AgentVC.git
   cd AgentVC
   python -m venv .venv
   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
   # macOS / Linux:      source .venv/bin/activate
   pip install -e .
   ```
   *(Make sure `avcs` and `avcs-mcp` are on `PATH`, or reference the full path to `avcs-mcp` in your agent's MCP config—see [docs/tool_integration.md](tool_integration.md).)*

2. **Clone the target repo and configure hooks + MCP:**
   ```bash
   git clone https://github.com/<org>/<demo-repo>.git
   cd <demo-repo>
   git checkout -b feat/my-task

   # If .avcs/config.yml is not already committed in the repo:
   avcs init --server https://agentvcs-demo.fly.dev --project demo --mcp antigravity,claude_code,codex,opencode

   # Always run locally because .git/hooks/ are not tracked by Git:
   avcs hooks install

   # Store your personal token (~/.avcs/credentials.json):
   avcs login --server https://agentvcs-demo.fly.dev --token <YOUR_TOKEN>

   # Verify connectivity:
   avcs status
   ```

3. **Start your AI coding agent** (Antigravity, Claude Code, Codex, or OpenCode) inside the repo directory so it connects to the `agentvcs` stdio MCP server.

---

## Option B: Zero-Cloud Fallback via Tailscale Funnel

If you cannot deploy to Fly.io, run `avcs-server` on one host laptop and expose it over HTTPS via **Tailscale Funnel**:

1. **Start the server locally with authentication enabled:**
   ```bash
   # Windows PowerShell:
   $env:AVCS_HOST = "127.0.0.1"
   $env:AVCS_PORT = "8000"
   $env:AVCS_DB_PATH = "data\avcs.db"
   $env:AVCS_MIRROR_DIR = "data\mirrors"
   $env:AVCS_DEV_NO_AUTH = "false"
   $env:AVCS_COOKIE_SECURE = "true"
   $env:AVCS_WEBHOOK_SECRET = "change-me-to-a-long-random-string"
   avcs-server
   ```
   *(Never use `start_server.py` without `--require-auth --keep-data` on a shared machine.)*

2. **Expose port `8000` over HTTPS with Tailscale Funnel:**
   ```bash
   tailscale funnel 8000
   ```
   Tailscale prints your public `https://<machine>.<tailnet>.ts.net` URL and terminates TLS automatically.

3. **Seed users & project against the same `AVCS_DB_PATH`:**
   ```bash
   avcs-admin add-human admin --admin
   avcs-admin add-human laptop-a
   avcs-admin add-human laptop-b
   avcs-admin add-human ci-bot
   avcs-admin add-project demo --repo-url https://github.com/<org>/<demo-repo>.git
   ```

4. **Point teammates and GitHub webhooks/CI** to `https://<machine>.<tailnet>.ts.net` using the same onboarding steps above.
