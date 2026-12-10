"""Client-side workspace helpers shared by the CLI and the MCP shim.

Reads `.avcs/config.yml`, stored credentials and the Git working tree, and expands
globs into concrete files or directory prefixes before anything is sent to the server.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from server.services.paths import InvalidPath, normalize_path

CONFIG_REL = Path(".avcs") / "config.yml"
GLOB_CHARS = set("*?[")
ZERO_SHA = "0" * 40


class WorkspaceError(RuntimeError):
    pass


def git(root: Path | str, *args: str, check: bool = True, timeout: float = 30) -> str:
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    if check and proc.returncode != 0:
        raise WorkspaceError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip() if proc.returncode == 0 else ""


def find_root(start: Path | None = None) -> Path:
    start = Path(start or os.environ.get("AVCS_REPO") or Path.cwd()).resolve()
    top = git(start, "rev-parse", "--show-toplevel", check=False)
    if top:
        return Path(top).resolve()
    for folder in [start, *start.parents]:
        if (folder / CONFIG_REL).exists():
            return folder
    return start


def load_config(root: Path) -> dict:
    path = root / CONFIG_REL
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise WorkspaceError(f"{path} must be a YAML mapping")
    return data


def credentials_path() -> Path:
    return Path(os.environ.get("AVCS_HOME") or (Path.home() / ".avcs")) / "credentials.json"


def load_credentials() -> dict[str, str]:
    path = credentials_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}


def save_credentials(server_url: str, token: str) -> Path:
    path = credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    creds = load_credentials()
    creds[server_url.strip().rstrip("/")] = token
    path.write_text(json.dumps(creds, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def session_path(root: Path) -> Path:
    return root / ".avcs" / "session.json"


def session_cache_key(server_url: str, project: str, tool: str, label: str | None, token: str | None) -> str:
    token_tag = hashlib.sha256((token or "").encode("utf-8")).hexdigest()[:12]
    return f"{server_url.rstrip('/')}|{project}|{tool}|{label or ''}|{token_tag}"


def load_cached_agent_id(root: Path, key: str) -> str | None:
    path = session_path(root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            val = data.get(key)
            return val if isinstance(val, str) and val else None
    except ValueError:
        return None
    return None


def save_cached_agent_id(root: Path, key: str, agent_id: str | None) -> None:
    avcs_dir = root / ".avcs"
    if not avcs_dir.is_dir():
        return
    path = session_path(root)
    data: dict[str, str] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = {k: v for k, v in loaded.items() if isinstance(v, str)}
        except ValueError:
            data = {}
    if agent_id is None:
        data.pop(key, None)
    else:
        data[key] = agent_id
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def current_branch(root: Path) -> str | None:
    if os.environ.get("AVCS_BRANCH"):
        return os.environ["AVCS_BRANCH"]
    if os.environ.get("GITHUB_HEAD_REF"):
        return os.environ["GITHUB_HEAD_REF"]
    name = git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    return name if name and name != "HEAD" else None


def base_sha(root: Path, default_branch: str) -> str | None:
    """The commit the branch started from: merge-base with the default branch."""
    for ref in (f"origin/{default_branch}", default_branch):
        sha = git(root, "merge-base", "HEAD", ref, check=False)
        if sha:
            return sha
    return git(root, "rev-parse", "HEAD", check=False) or None


@dataclass
class Workspace:
    root: Path
    config: dict
    server_url: str
    token: str | None
    project: str
    tool: str
    label: str | None

    @property
    def default_branch(self) -> str:
        return str(self.config.get("default_branch", "main"))

    def branch(self) -> str | None:
        return current_branch(self.root)

    def base_sha(self) -> str | None:
        return base_sha(self.root, self.default_branch)


def load_workspace(start: Path | None = None, tool: str | None = None) -> Workspace:
    root = find_root(start)
    config = load_config(root)
    server_url = (os.environ.get("AVCS_SERVER_URL") or config.get("server_url") or "").strip().rstrip("/")
    project = (os.environ.get("AVCS_PROJECT") or config.get("project") or "").strip()
    token = os.environ.get("AVCS_TOKEN") or (load_credentials().get(server_url) if server_url else None)
    tool_name = (tool or os.environ.get("AVCS_TOOL") or "custom").lower()
    label = os.environ.get("AVCS_AGENT_LABEL") or current_branch(root) or "default"
    return Workspace(root, config, server_url, token, project, tool_name, label)


def _tracked_files(root: Path) -> list[str]:
    out = git(root, "ls-files", "--cached", "--others", "--exclude-standard", check=False)
    return [line for line in out.splitlines() if line]


def to_repo_relative(raw: str, root: Path, cwd: Path | None = None) -> str:
    """Interpret `raw` relative to the repo root (or cwd when inside a subfolder)."""
    raw = raw.strip().replace("\\", "/")
    keep_dir = raw.endswith("/")
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            rel = candidate.resolve().relative_to(root)
        except ValueError as exc:
            raise WorkspaceError(f"{raw} is outside the repository") from exc
        raw = rel.as_posix()
    elif cwd is not None and Path(cwd).resolve() != root:
        try:
            raw = (Path(cwd).resolve() / raw).resolve().relative_to(root).as_posix()
        except ValueError as exc:
            raise WorkspaceError(f"{raw} is outside the repository") from exc
    if keep_dir and not raw.endswith("/"):
        raw += "/"
    return raw


def expand_paths(raw_paths: list[str], root: Path, cwd: Path | None = None) -> list[str]:
    """Expand globs against the working tree into concrete files; folders become `dir/` prefixes."""
    out: list[str] = []
    files: list[str] | None = None
    for raw in raw_paths:
        rel = to_repo_relative(raw, root, cwd)
        if GLOB_CHARS & set(rel):
            import pathspec

            if files is None:
                files = _tracked_files(root)
            spec = pathspec.GitIgnoreSpec.from_lines([rel])
            matched = sorted(f for f in files if spec.match_file(f))
            if not matched:
                raise WorkspaceError(f"glob {raw!r} matched no files")
            out += matched
            continue
        if (root / rel).is_dir() and not rel.endswith("/"):
            rel += "/"
        try:
            out.append(normalize_path(rel))
        except InvalidPath as exc:
            raise WorkspaceError(str(exc)) from exc
    return list(dict.fromkeys(out))


def changed_files(root: Path, base: str, head: str) -> list[str]:
    # Three dots: changes on head since it forked from base (what a PR introduces).
    out = git(root, "diff", "--name-only", "--no-renames", f"{base}...{head}")
    return [line for line in out.splitlines() if line]


def staged_files(root: Path) -> list[str]:
    out = git(root, "diff", "--cached", "--name-only", "--no-renames")
    return [line for line in out.splitlines() if line]


def push_ranges(root: Path, stdin_text: str, default_branch: str) -> list[tuple[str | None, str, str]]:
    """Parse pre-push hook stdin into (branch, base, head) ranges."""
    ranges = []
    for line in stdin_text.splitlines():
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, _remote_ref, remote_sha = parts
        if local_sha == ZERO_SHA:
            continue  # deleting a remote branch
        branch = local_ref[len("refs/heads/"):] if local_ref.startswith("refs/heads/") else None
        if remote_sha != ZERO_SHA and _commit_exists(root, remote_sha):
            base = remote_sha
        else:
            base = (git(root, "merge-base", local_sha, f"origin/{default_branch}", check=False)
                    or git(root, "merge-base", local_sha, default_branch, check=False))
            if not base:
                continue
        ranges.append((branch, base, local_sha))
    return ranges


def _commit_exists(root: Path, sha: str) -> bool:
    proc = subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{sha}^{{commit}}"],
                          capture_output=True)
    return proc.returncode == 0
