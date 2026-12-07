"""Helpers that build throwaway Git repositories for tests and the demo."""

from __future__ import annotations

import subprocess
from pathlib import Path

GIT_ENV_ARGS = ["-c", "user.name=AVCS Test", "-c", "user.email=test@example.invalid",
                "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]


def git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *GIT_ENV_ARGS, *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout.strip()


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit_all(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


class RepoPair:
    """A bare `origin` plus a working clone, like a GitHub repo and a developer checkout."""

    def __init__(self, base: Path, files: dict[str, str]):
        self.origin = base / "origin.git"
        self.work = base / "work"
        base.mkdir(parents=True, exist_ok=True)
        git(base, "init", "-q", "--bare", str(self.origin))
        git(base, "init", "-q", str(self.work))
        for rel, text in files.items():
            write(self.work, rel, text)
        commit_all(self.work, "initial")
        git(self.work, "remote", "add", "origin", str(self.origin))
        git(self.work, "push", "-q", "origin", "main")

    def clone(self, name: str) -> Path:
        target = self.origin.parent / name
        git(self.origin.parent, "clone", "-q", str(self.origin), str(target))
        return target

    def branch(self, name: str, changes: dict[str, str], start: str = "main", repo: Path | None = None) -> str:
        repo = repo or self.work
        git(repo, "checkout", "-q", "-B", name, start)
        for rel, text in changes.items():
            write(repo, rel, text)
        sha = commit_all(repo, f"work on {name}")
        git(repo, "push", "-q", "-f", "origin", name)
        git(repo, "checkout", "-q", "main")
        return sha


SAMPLE_FILES = {
    "app/__init__.py": "",
    "app/models.py": "class User:\n    def __init__(self, name):\n        self.name = name\n",
    "app/auth.py": ("from app.models import User\n\n\n"
                    "def get_current_user(token):\n    return User(token)\n"),
    "app/tasks.py": ("from app.auth import get_current_user\n\n\n"
                     "def list_tasks(token):\n    user = get_current_user(token)\n    return [user.name]\n"),
    "app/user.py": ("from app import auth\n\n\n"
                    "def profile(token):\n    return auth.get_current_user(token).name\n"),
    "app/unrelated.py": "def helper():\n    return 1\n",
    "docs/api.md": "Call get_current_user with a token.\nRoute: /tasks/{task_id}\n",
    "README.md": "sample\n",
}
