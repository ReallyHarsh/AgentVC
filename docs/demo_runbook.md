# Demo runbook

The commands are for Windows PowerShell, run from the repository root. On macOS or Linux, use
`source .venv/bin/activate` and `export VAR=value` instead.

## 1. Install (once)

Needs Python 3.12 or newer and Git 2.38 or newer (`git --version`).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
```

## 2. Start the server

```powershell
$env:AVCS_WEBHOOK_SECRET = "demo-secret-change-me"
$env:AVCS_DB_PATH = "data\avcs.db"
$env:AVCS_MIRROR_DIR = "data\mirrors"
avcs-server
```

It listens on http://127.0.0.1:8000 by default (`AVCS_HOST`, `AVCS_PORT`).
- Health check: http://127.0.0.1:8000/healthz.
- API docs: http://127.0.0.1:8000/docs.

To reach it from other machines, set `AVCS_HOST=0.0.0.0` and expose it only over Tailscale or a trusted LAN.
Use HTTPS (a reverse proxy) when crossing untrusted networks, and
then set `AVCS_COOKIE_SECURE=true`.

## 3. Scripted demo (self-contained)

In a second PowerShell window, using the same venv and the **same** `AVCS_DB_PATH`, because
`--bootstrap` writes the project and humans directly into the database:

```powershell
.\.venv\Scripts\Activate.ps1
$env:AVCS_DB_PATH = "data\avcs.db"
python demo\scripted_agents.py --server http://127.0.0.1:8000 --webhook-secret demo-secret-change-me --bootstrap --pause 3
```

1. It prints a dashboard admin token. Open http://127.0.0.1:8000, paste the token, and keep the
   dashboard on the projector while the script continues (`--pause 3` gives about 3 s per step).
2. The script narrates each step and prints a JSON summary at the end.
3. Re-running `--bootstrap` rotates the scripted humans' tokens and registers a fresh repo path for
   project `demo`, so the scenario can be repeated back to back.

## 4. Live demo with real agents

1. Create humans and the project. Each token is printed once.

   ```powershell
   avcs-admin add-human admin --admin
   avcs-admin add-human asha
   avcs-admin add-human ben
   avcs-admin add-project demo --repo-url https://github.com/<you>/<demo-repo>.git --config demo-repo\.avcs\config.yml
   ```

   The server clones `--repo-url` without prompting. A **private** repository
   requires pre-configured Git credentials on the server host (for example, a read-only deploy key with an SSH URL or a credential helper).

2. In GitHub, open the demo repository's Settings, then Webhooks, and set:
   - Payload URL: `https://<server>/webhooks/github`
   - Content type: `application/json`
   - Secret: the value of `AVCS_WEBHOOK_SECRET`
   - Events: `push`, `pull_request`, `delete`

3. Set up each developer's clone, each on its own branch:

   ```powershell
   avcs init --server http://<server>:8000 --project demo --mcp claude_code,codex --ci-workflow
   avcs login
   ```

   `avcs login` prompts for the token. Then start the agent tool and confirm that it lists the `agentvcs` MCP server (see `docs/tool_integration.md`).

4. Follow `demo/scenario.md` and watch the dashboard. For admins, Approve and Release are on the claim board, and Force is on contested entries in the conflict feed.

For the GitHub Action, the generated `.github/workflows/agentvcs.yml` needs these repository settings:
- secret `AVCS_TOKEN`: a token for a CI human;
- variable `AVCS_SERVER_URL`.

## 5. Docker

```powershell
Copy-Item .env.example .env      # then edit AVCS_WEBHOOK_SECRET
docker compose up -d --build
docker compose exec agentvcs avcs-admin add-human admin --admin
docker compose exec agentvcs avcs-admin add-project demo --repo-url https://github.com/<you>/<demo-repo>.git
docker compose logs -f
```

The database and mirrors live in the `avcs-data` volume, mounted at `/data`.

## 6. Backups

SQLite in WAL mode can be copied safely with its online backup API. This command works while the server is running:

```powershell
python -c "import sqlite3; s=sqlite3.connect('data/avcs.db'); d=sqlite3.connect('data/avcs-backup.db'); s.backup(d); d.close(); s.close()"
```

In Docker:

```powershell
docker compose exec agentvcs python -c "import sqlite3; s=sqlite3.connect('/data/avcs.db'); d=sqlite3.connect('/data/avcs-backup.db'); s.backup(d)"
docker compose cp agentvcs:/data/avcs-backup.db .\avcs-backup.db
```

The mirrors do not need backing up. They are re-cloned from `repo_url` on demand.

## 7. Benchmark

```powershell
python bench\run_benchmark.py --runs 3
```

It starts its own in-process server on a free port with a throwaway database. Results go to
`bench\results\benchmark-<UTC stamp>.json` and `.md`.
