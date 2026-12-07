"""`avcs init` and `avcs hooks install`: write the protocol, config, hooks and MCP configs."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from cli.workspace import CONFIG_REL, WorkspaceError, git
from server.resources import resource_dir

BEGIN = "<!-- avcs:begin"
END = "<!-- avcs:end -->"
HOOK_MARKER = "AgentVCS pre-"
RULES_FILES = {"AGENTS.md": "AGENTS.md.tmpl", "CLAUDE.md": "CLAUDE.md.tmpl"}

# Target files per agent tool, as documented by each tool (see docs/tool_integration.md).
MCP_TARGETS = {
    "claude_code": (".mcp.json", "claude_code.mcp.json"),
    "codex": (".codex/config.toml", "codex.config.toml"),
    "opencode": ("opencode.json", "opencode.json"),
    "antigravity": (".agents/mcp_config.json", "antigravity.mcp_config.json"),
}


def _template(name: str) -> str:
    return (resource_dir("templates") / name).read_text(encoding="utf-8")


def upsert_block(existing: str, block: str) -> str:
    """Replace the managed block between markers, or append it."""
    block = block.strip() + "\n"
    pattern = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.DOTALL)
    if pattern.search(existing):
        return pattern.sub(lambda _: block, existing, count=1)
    if existing and not existing.endswith("\n"):
        existing += "\n"
    return existing + ("\n" if existing else "") + block


def write_rules(root: Path) -> list[str]:
    done = []
    for filename, template in RULES_FILES.items():
        path = root / filename
        before = path.read_text(encoding="utf-8") if path.exists() else ""
        after = upsert_block(before, _template(template))
        if after != before:
            path.write_text(after, encoding="utf-8")
            done.append(f"{'updated' if before else 'created'} {filename}")
        else:
            done.append(f"{filename} already up to date")
    return done


def write_config(root: Path, server_url: str, project: str, default_branch: str, force: bool) -> str:
    path = root / CONFIG_REL
    if path.exists() and not force:
        return f"kept existing {CONFIG_REL.as_posix()} (use --force to overwrite)"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = _template("config.yml.tmpl").format(server_url=server_url, project=project,
                                               default_branch=default_branch)
    path.write_text(text, encoding="utf-8")
    return f"wrote {CONFIG_REL.as_posix()}"


def ensure_gitignore_session(root: Path) -> str:
    entry = ".avcs/session.json"
    gi = root / ".gitignore"
    existing = gi.read_text(encoding="utf-8") if gi.exists() else ""
    lines = [ln.strip() for ln in existing.splitlines()]
    if entry in lines:
        return ".gitignore already ignores .avcs/session.json"
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    gi.write_text(existing + prefix + entry + "\n", encoding="utf-8")
    return "added .avcs/session.json to .gitignore"


def _merge_json(path: Path, template: dict) -> str:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return f"skipped {path.name}: existing file is not plain JSON; add the agentvcs server by hand"
    else:
        data = {}

    def merge(dst: dict, src: dict) -> None:
        for key, value in src.items():
            if isinstance(value, dict) and isinstance(dst.get(key), dict):
                merge(dst[key], value)
            else:
                dst[key] = value

    merge(data, template)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"wrote MCP config {path.as_posix()}"


def write_mcp_configs(root: Path, tools: list[str]) -> list[str]:
    done = []
    for tool in tools:
        if tool not in MCP_TARGETS:
            raise WorkspaceError(f"unknown tool {tool!r}; choose from {', '.join(MCP_TARGETS)}")
        rel, template_name = MCP_TARGETS[tool]
        path = root / rel
        template = _template(f"mcp/{template_name}")
        if rel.endswith(".toml"):
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            if "[mcp_servers.agentvcs]" in existing:
                done.append(f"{rel} already configured")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text((existing + "\n" if existing else "") + template, encoding="utf-8")
            done.append(f"wrote MCP config {rel}")
        else:
            done.append(_merge_json(path, json.loads(template)))
    return done


def write_workflow(root: Path, project: str, force: bool) -> str:
    path = root / ".github" / "workflows" / "agentvcs.yml"
    if path.exists() and not force:
        return "kept existing .github/workflows/agentvcs.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_template("workflows/agentvcs.yml").replace("{project}", project), encoding="utf-8")
    return "wrote .github/workflows/agentvcs.yml (set AVCS_SERVER_URL variable and AVCS_TOKEN secret)"


def _avcs_bin() -> str:
    found = shutil.which("avcs") or (sys.argv[0] if Path(sys.argv[0]).name.startswith("avcs") else None)
    return Path(found).resolve().as_posix() if found else "avcs"


def hooks_dir(root: Path) -> Path:
    rel = git(root, "rev-parse", "--git-path", "hooks")
    path = Path(rel)
    return path if path.is_absolute() else (root / path)


def install_hooks(root: Path, pre_commit: bool = False, force: bool = False) -> list[str]:
    directory = hooks_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    names = ["pre-push"] + (["pre-commit"] if pre_commit else [])
    done = []
    for name in names:
        target = directory / name
        if target.exists() and HOOK_MARKER not in target.read_text(encoding="utf-8", errors="replace") and not force:
            done.append(f"skipped {name}: an existing non-AgentVCS hook is installed (use --force)")
            continue
        text = _template(f"hooks/{name}").replace("{avcs_bin}", _avcs_bin())
        target.write_text(text, encoding="utf-8", newline="\n")
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        done.append(f"installed {name} hook")
    return done


def uninstall_hooks(root: Path) -> list[str]:
    done = []
    for name in ("pre-push", "pre-commit"):
        target = hooks_dir(root) / name
        if target.exists() and HOOK_MARKER in target.read_text(encoding="utf-8", errors="replace"):
            target.unlink()
            done.append(f"removed {name} hook")
    return done


def init_repo(root: Path, server_url: str, project: str, default_branch: str = "main",
              mcp_tools: list[str] | None = None, hooks: bool = True, pre_commit: bool = False,
              force: bool = False, ci_workflow: bool = False) -> list[str]:
    if not server_url or not project:
        raise WorkspaceError("--server and --project are required")
    if not os.path.isdir(root / ".git") and not git(root, "rev-parse", "--git-dir", check=False):
        raise WorkspaceError(f"{root} is not a Git repository")
    actions = [write_config(root, server_url, project, default_branch, force),
               ensure_gitignore_session(root)]
    actions += write_rules(root)
    if mcp_tools:
        actions += write_mcp_configs(root, mcp_tools)
    if ci_workflow:
        actions.append(write_workflow(root, project, force))
    if hooks:
        actions += install_hooks(root, pre_commit=pre_commit, force=force)
    return actions
