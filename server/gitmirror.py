"""Read-only bare mirrors of project repositories, used by the analysis worker.

Only `git` read operations and fetches run here; repository code is never executed.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger("avcs.gitmirror")

MIN_MERGE_TREE_VERSION = (2, 38)  # `git merge-tree --write-tree`
_SAFE_CONFIG = [
    "-c", "protocol.ext.allow=never",
    "-c", "core.hooksPath=" + os.devnull,
    "-c", "core.fsmonitor=false",
]
_BRANCH_RE = re.compile(r"^(?!-)(?!.*\.\.)[^\s~^:?*\[\\\x00-\x1f]+$")


class GitError(RuntimeError):
    pass


def git_version() -> tuple[int, ...]:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    return tuple(int(x) for x in match.groups() if x is not None) if match else (0,)


def valid_branch(name: str | None) -> bool:
    return bool(name) and bool(_BRANCH_RE.match(name)) and not name.endswith((".lock", "/"))


class GitMirror:
    def __init__(self, base_dir: Path, fetch_interval: float = 0.0):
        self.base_dir = Path(base_dir)
        self.fetch_interval = fetch_interval
        self._locks: dict[str, threading.Lock] = {}
        self._last_fetch: dict[str, float] = {}
        self._guard = threading.Lock()

    def path(self, project_id: str) -> Path:
        return self.base_dir / f"{project_id}.git"

    def _lock(self, project_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(project_id, threading.Lock())

    @staticmethod
    def _env() -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_ASKPASS"] = ""
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
        return env

    def run(self, project_id: str, *args: str, timeout: float = 10.0,
            check: bool = True) -> subprocess.CompletedProcess:
        cmd = ["git", *_SAFE_CONFIG, "--git-dir", str(self.path(project_id)), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=self._env())
        if check and proc.returncode != 0:
            raise GitError(f"git {' '.join(args[:3])} failed: {proc.stderr.strip()[:500]}")
        return proc

    def run_bytes(self, project_id: str, *args: str, timeout: float = 10.0,
                  check: bool = True) -> subprocess.CompletedProcess:
        cmd = ["git", *_SAFE_CONFIG, "--git-dir", str(self.path(project_id)), *args]
        proc = subprocess.run(cmd, capture_output=True, text=False, timeout=timeout, env=self._env())
        if check and proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:500]
            raise GitError(f"git {' '.join(args[:3])} failed: {err}")
        return proc

    def exists(self, project_id: str) -> bool:
        return (self.path(project_id) / "HEAD").exists()

    def sync(self, project_id: str, repo_url: str | None, force: bool = False) -> bool:
        """Clone or fetch the mirror. Returns False when no repo URL is configured."""
        if not repo_url:
            return self.exists(project_id)
        with self._lock(project_id):
            now = time.monotonic()
            if (not force and self.exists(project_id)
                    and now - self._last_fetch.get(project_id, 0) < self.fetch_interval):
                return True
            target = self.path(project_id)
            if not self.exists(project_id):
                target.parent.mkdir(parents=True, exist_ok=True)
                cmd = ["git", *_SAFE_CONFIG, "clone", "--mirror", "--quiet", "--", repo_url, str(target)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, env=self._env())
                if proc.returncode != 0:
                    raise GitError(f"mirror clone failed: {proc.stderr.strip()[:500]}")
            else:
                self.run(project_id, "remote", "update", "--prune", timeout=300)
            self._last_fetch[project_id] = time.monotonic()
            return True

    def has_branch(self, project_id: str, branch: str) -> bool:
        if not valid_branch(branch) or not self.exists(project_id):
            return False
        proc = self.run(project_id, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}",
                        check=False)
        return proc.returncode == 0

    def commit_exists(self, project_id: str, sha: str | None) -> bool:
        if not sha or not re.fullmatch(r"[0-9a-fA-F]{4,64}", sha):
            return False
        return self.run(project_id, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0

    def merge_base(self, project_id: str, a: str, b: str) -> str | None:
        proc = self.run(project_id, "merge-base", a, b, check=False)
        return proc.stdout.strip() or None if proc.returncode == 0 else None

    def changed_files(self, project_id: str, base: str, head: str) -> list[str]:
        out = self.run(project_id, "diff", "--name-only", "--no-renames", base, head, "--").stdout
        return sorted({line.strip() for line in out.splitlines() if line.strip()})

    def changed_files_three_dot(self, project_id: str, base: str, head: str) -> list[str]:
        out = self.run(project_id, "diff", "--name-only", "--no-renames", f"{base}...{head}", "--").stdout
        return sorted({line.strip() for line in out.splitlines() if line.strip()})

    def list_files(self, project_id: str, ref: str) -> list[str]:
        out = self.run(project_id, "ls-tree", "-r", "--name-only", ref).stdout
        return [line for line in out.splitlines() if line]

    def read_blob(self, project_id: str, ref: str, path: str, max_bytes: int = 1_000_000) -> str | None:
        size = self.run(project_id, "cat-file", "-s", f"{ref}:{path}", check=False)
        if size.returncode != 0 or int(size.stdout.strip() or 0) > max_bytes:
            return None
        return self.run(project_id, "cat-file", "blob", f"{ref}:{path}").stdout

    def grep(self, project_id: str, ref: str, pattern: str, *, word: bool, fixed: bool,
             pathspecs: list[str]) -> list[str]:
        args = ["grep", "-l", "-I"]
        if word:
            args.append("-w")
        if fixed:
            args.append("-F")
        args += ["-e", pattern, ref, "--", *pathspecs]
        proc = self.run(project_id, *args, check=False)
        if proc.returncode not in (0, 1):
            raise GitError(f"git grep failed: {proc.stderr.strip()[:300]}")
        prefix = f"{ref}:"
        return sorted({line[len(prefix):] if line.startswith(prefix) else line
                       for line in proc.stdout.splitlines() if line})
