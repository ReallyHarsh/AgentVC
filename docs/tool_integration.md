# Agent tool integration

**Status:**
- **Verified end-to-end with real tools (2026-12-08):** **Antigravity** (`.agents/mcp_config.json`) and **OpenCode** (`opencode.json` / `opencode.jsonc`) connected to a live local `avcs-server` over stdio MCP (`avcs-mcp.exe`), executed `get_ledger`, `claim`, `declare_interface_change` (with blast-radius detection of unclaimed `sample_app/tasks.py` and `inferred_shared` Python deps), and `release`.
- **Configured per docs (not yet run with real CLI binaries):** **Claude Code** and **OpenAI Codex CLI** (verified via protocol tests in `tests/test_mcp.py` and `tests/test_mcp_stdio.py`).

What *was* tested:
- `avcs-mcp` was launched as a real stdio subprocess by the official MCP Python client (`tests/test_mcp.py`). Two identities ran it, with `AVCS_TOOL=codex` and `AVCS_TOOL=claude_code`.
  - Agent A lists the tools, reads the ledger and claims `app/auth.py`.
  - Agent B is `contested`, with Asha/codex and her intent named. It claims other work and gets a brief that names the holder.
  - Agent A then edits and releases.
  - This is the protocol test standing in for real tools. It is not a substitute for them.
- `avcs init --mcp <tool>` writes the config files shown below (`tests/test_cli.py`, and a manual run from the installed wheel).

## How every tool connects

All tools use the same stdio server:

- **Command.** `avcs-mcp` is a console script installed by `pip install` of this project. It must be on the `PATH` the agent tool sees, so activate the venv first or use the absolute path to `avcs-mcp(.exe)`.
- **Identity.** The server reads `.avcs/config.yml` (server URL, project) from the working tree. It reads the personal token from `AVCS_TOKEN`, or from the credentials file written by `avcs login` (`~/.avcs/credentials.json`, or `$AVCS_HOME/credentials.json`).
- **Tool name.** `AVCS_TOOL` sets the tool name the dashboard shows. The server treats it as a free-form label.
- **Agent label.** It defaults to the current Git branch and can be overridden with `AVCS_AGENT_LABEL`.
- **Writing the configs.** `avcs init --server <url> --project <id> --mcp claude_code,codex,opencode,antigravity` writes the rules files and the MCP config for each listed tool. Existing JSON configs are merged: only the `agentvcs` entry is added or replaced. An existing Codex TOML gets the `agentvcs` table appended once.

The rules text (README §8.1) is written into `AGENTS.md` and `CLAUDE.md` between
`<!-- avcs:begin -->` and `<!-- avcs:end -->` markers. Running `avcs init` again replaces only that block.

## Claude Code

- **Sources:** https://code.claude.com/docs/en/mcp and https://code.claude.com/docs/en/memory
- **MCP config:** project scope `.mcp.json` at the repo root, under `mcpServers`. Documented fields for stdio are `type: "stdio"`, `command`, `args` and `env`. Written by `avcs init --mcp claude_code`:

  ```json
  {"mcpServers": {"agentvcs": {"type": "stdio", "command": "avcs-mcp", "args": [],
                               "env": {"AVCS_TOOL": "claude_code"}}}}
  ```

  Equivalent CLI: `claude mcp add --transport stdio --env AVCS_TOOL=claude_code agentvcs -- avcs-mcp`.
- **Rules file:** `CLAUDE.md` (also `.claude/CLAUDE.md`). Claude Code reads `AGENTS.md` only when no `CLAUDE.md` exists. Because `avcs init` writes both files, the protocol is in `CLAUDE.md`.
- **Not confirmed:** the verbatim `.mcp.json` stdio example. The entry shape above comes from the documented `add-json` example.

## OpenAI Codex CLI

- **Sources:** https://developers.openai.com/codex/mcp and https://developers.openai.com/codex/guides/agents-md. At fetch time these redirected to learn.chatgpt.com pages with the same content.
- **MCP config:** user scope `~/.codex/config.toml`. A project-scoped `.codex/config.toml` is documented to work **only for trusted projects**. Written by `avcs init --mcp codex`:

  ```toml
  [mcp_servers.agentvcs]
  command = "avcs-mcp"
  args = []

  [mcp_servers.agentvcs.env]
  AVCS_TOOL = "codex"
  ```

  Equivalent CLI: `codex mcp add agentvcs --env AVCS_TOOL=codex -- avcs-mcp`. That writes to the user config.
- **Rules file:** `AGENTS.md`, read from the Git root down to the working directory, together with `AGENTS.override.md` and the global `~/.codex/AGENTS.md`.
- **Not confirmed verbatim:** the TOML key layout came from a summary of the docs page, not from verbatim text.

## OpenCode

- **Sources:** https://opencode.ai/docs/mcp-servers/ and https://opencode.ai/docs/rules/
- **MCP config:** project config `opencode.json` (or `opencode.jsonc`, both observed working in OpenCode):
  `mcp.servers.<name>` with `type: "local"`, `command` as an array, and `environment`, not `env`. Written by `avcs init --mcp opencode` to `opencode.json` at the repo root:

  ```json
  {"$schema": "https://opencode.ai/config.json",
   "mcp": {"servers": {"agentvcs": {"type": "local", "command": ["avcs-mcp"],
                                    "environment": {"AVCS_TOOL": "opencode"}}}}}
  ```

  Equivalent CLI: `opencode mcp add agentvcs --env AVCS_TOOL=opencode -- avcs-mcp`. It writes to the project configuration.
- **Rules file:** `AGENTS.md`. In a directory without one, OpenCode falls back to `CLAUDE.md`.
- **Verified (2026-12-08):** OpenCode loaded the `agentvcs` MCP server from `opencode.json` / `opencode.jsonc` when pointing `command` to `avcs-mcp.exe` (with `AVCS_TOKEN` in `environment` when running multiple identities on one machine), ran `get_ledger`, `claim`, and `declare_interface_change`, and honored `unclaimed_files` from the blast-radius report.

## Google Antigravity

- **Sources:** https://antigravity.google/docs/mcp and https://antigravity.google/docs/rules/
- **MCP config:** workspace `<workspace>/.agents/mcp_config.json`, or global `~/.gemini/config/mcp_config.json`. The key is `mcpServers`, with `command`, `args` and `env`. Written by `avcs init --mcp antigravity`:

  ```json
  {"mcpServers": {"agentvcs": {"command": "avcs-mcp", "args": [], "env": {"AVCS_TOOL": "antigravity"}}}}
  ```

  Equivalent CLI: `agy mcp add -e AVCS_TOOL=antigravity agentvcs -- avcs-mcp`.
- **Rules file:** `AGENTS.md` or `GEMINI.md` in the workspace and its parents, `.agents/rules/*.md`, and global files under `~/.gemini/`. `avcs init` writes `AGENTS.md`, which Antigravity reads. No `GEMINI.md` is written.
- **Verified (2026-12-08):** Antigravity connected to `avcs-mcp.exe` via `.agents/mcp_config.json`, registered `asha (antigravity)`, claimed `sample_app/auth.py` + `sample_app/user.py`, declared the `get_current_user` contract, and released with summary.

## Tools without MCP

Any agent that can run shell commands can use the CLI instead. The rules block lists the CLI equivalents:
- `avcs status`
- `avcs claim`
- `avcs check`
- `avcs declare`
- `avcs inbox`
- `avcs release`
- `avcs decide`
- `avcs brief`

Set `AVCS_TOOL` in that agent's environment to give it a recognizable name on the dashboard.

## Closing the Phase 2 gap (procedure for a real two-tool run)

1. Start the server and create two humans with `avcs-admin` (see `docs/demo_runbook.md`).
2. In two clones of the demo repo, each on its own branch, run these commands:
   - `avcs init --server ... --project demo --mcp <tool>`
   - `avcs login --token <token>`
3. Start tool A, for example Claude Code, in clone 1 and tool B, for example Codex, in clone 2. Confirm that each tool lists the `agentvcs` MCP server.
4. Ask A to edit `sample_app/auth.py`. Then ask B to edit the same file. B must report `contested`, naming A's human, tool and intent.
5. Have A release with a summary. Confirm that B can now claim.
6. Record here the exact tool versions, any config changes that were needed, and what happened. Until then, treat this file as "configured per docs, untested".
