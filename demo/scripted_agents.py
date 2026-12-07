"""Deterministic scripted agents: the fallback for the live demo, and the benchmark workload.

Three scripted "agents" (asha/codex, ben/claude_code, cara/opencode) work on a copy of
demo/sample_app in a throwaway Git repository. GitHub is simulated: a local bare repo is
`origin`, and signed webhook events are sent to the server after pushes and merges.

Usage (server already running with AVCS_WEBHOOK_SECRET set, same machine):
    python demo/scripted_agents.py --server http://127.0.0.1:8000 --bootstrap --pause 3

`--bootstrap` registers the project and the three humans directly in the server database
(AVCS_DB_PATH) and prints an admin token for the dashboard.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli.client import AvcsClient  # noqa: E402

SAMPLE_APP = REPO_ROOT / "demo" / "sample_app"
GIT_ID = ["-c", "user.name=Scripted Agent", "-c", "user.email=agent@example.invalid", "-c", "commit.gpgsign=false",
          "-c", "init.defaultBranch=main", "-c", "core.autocrlf=false"]
AGENTS = [("asha", "codex"), ("ben", "claude_code"), ("cara", "opencode")]

# ---- the edits each agent makes (real code; the sample tests pass after a correct merge) ----

ASHA_AUTH = '''"""Authentication helpers."""

from __future__ import annotations

from fastapi import HTTPException, Request

from .models import STORE, User


def get_current_user(request: Request) -> User:
    """Return the user for the request's bearer token or raise 401."""
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    user = STORE.users.get(token)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid token")
    return user
'''

ASHA_USER = '''"""User routes."""

from __future__ import annotations

from fastapi import APIRouter, Request

from . import auth

router = APIRouter()


@router.get("/me")
def me(request: Request) -> dict:
    user = auth.get_current_user(request)
    return {"id": user.id, "name": user.name}
'''

BEN_TASKS_ADAPTED = '''"""Task routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .auth import get_current_user
from .models import STORE

router = APIRouter()


class NewTask(BaseModel):
    title: str
    due: str | None = None


@router.get("/tasks")
def list_tasks(request: Request) -> list[dict]:
    user = get_current_user(request)
    return [vars(t) for t in STORE.tasks.values() if t.owner_id == user.id]


@router.post("/tasks")
def create_task(body: NewTask, request: Request) -> dict:
    user = get_current_user(request)
    task = STORE.add_task(user, body.title)
    task.due = body.due
    return vars(task)


@router.post("/tasks/{task_id}/done")
def complete_task(task_id: int, request: Request) -> dict:
    user = get_current_user(request)
    task = STORE.tasks.get(task_id)
    if task is None or task.owner_id != user.id:
        raise HTTPException(status_code=404, detail="task not found")
    task.done = True
    return vars(task)
'''

# Same feature written against the OLD signature: what Ben writes when nobody tells him.
BEN_TASKS_UNAWARE = BEN_TASKS_ADAPTED.replace(
    "from fastapi import APIRouter, HTTPException, Request", "from fastapi import APIRouter, Depends, HTTPException"
).replace("from .auth import get_current_user", "from .auth import bearer_token, get_current_user").replace(
    "request: Request", "token: str = Depends(bearer_token)").replace("get_current_user(request)", "get_current_user(token)")


def ben_models(original: str) -> str:
    return original.replace("    done: bool = False\n", "    done: bool = False\n    due: str | None = None\n")


def cara_auth(original: str) -> str:
    """Cara's own take on auth: reject blank tokens early (edits the same lines as Asha)."""
    return original.replace(
        '    user = STORE.users.get(token)\n',
        '    if not token.strip():\n        raise HTTPException(status_code=401, detail="missing token")\n'
        '    user = STORE.users.get(token.strip())\n')


# ---- git and GitHub simulation -------------------------------------------------------------

def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", *GIT_ID, *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip()}")
    return proc


@dataclass
class GitHubSim:
    workdir: Path
    server_url: str | None = None
    webhook_secret: str | None = None
    origin: Path = field(init=False)

    def __post_init__(self) -> None:
        self.origin = self.workdir / "origin.git"

    def create(self) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        git(self.workdir, "init", "-q", "--bare", str(self.origin))
        seed = self.workdir / "seed"
        git(self.workdir, "init", "-q", str(seed))
        shutil.copytree(SAMPLE_APP, seed / "sample_app", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (seed / "README.md").write_text("# Sample task manager\n\nShared project for the AgentVCS demo.\n",
                                        encoding="utf-8")
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", "Sample task manager")
        git(seed, "remote", "add", "origin", str(self.origin))
        git(seed, "push", "-q", "origin", "main")

    def clone(self, name: str) -> Path:
        path = self.workdir / name
        git(self.workdir, "clone", "-q", str(self.origin), str(path))
        return path

    def webhook(self, event: str, payload: dict) -> None:
        if not (self.server_url and self.webhook_secret):
            return
        payload = dict(payload, repository={"clone_url": str(self.origin), "full_name": "demo/origin"})
        body = json.dumps(payload).encode()
        sig = "sha256=" + hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        r = httpx.post(f"{self.server_url}/webhooks/github", content=body, timeout=60,
                       headers={"X-GitHub-Event": event, "X-Hub-Signature-256": sig,
                                "Content-Type": "application/json"})
        r.raise_for_status()

    def push(self, repo: Path, branch: str, no_verify: bool = True) -> None:
        git(repo, "push", "-q", *(["--no-verify"] if no_verify else []), "origin", branch)
        sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        self.webhook("push", {"ref": f"refs/heads/{branch}", "after": sha, "deleted": False})

    def merge_pr(self, integrator: Path, branch: str, number: int) -> bool:
        """Merge origin/<branch> into main like a human pressing Merge. False on conflict."""
        git(integrator, "fetch", "-q", "origin")
        git(integrator, "checkout", "-q", "main")
        git(integrator, "reset", "-q", "--hard", "origin/main")
        merged = git(integrator, "merge", "--no-ff", "-q", "-m", f"Merge {branch}", f"origin/{branch}",
                     check=False)
        if merged.returncode != 0:
            git(integrator, "merge", "--abort", check=False)
            return False
        git(integrator, "push", "-q", "origin", "main")
        self.webhook("pull_request", {"action": "closed",
                                      "pull_request": {"merged": True, "number": number, "head": {"ref": branch}}})
        return True

    def delete_branch(self, branch: str) -> None:
        git(self.workdir, "--git-dir", str(self.origin), "branch", "-D", branch, check=False)
        self.webhook("delete", {"ref_type": "branch", "ref": branch})


def run_tests(repo: Path) -> bool:
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "sample_app/tests"],
                          cwd=repo, capture_output=True, text=True)
    return proc.returncode == 0


def write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).write_text(text, encoding="utf-8", newline="\n")


def read(repo: Path, rel: str) -> str:
    return (repo / rel).read_text(encoding="utf-8")


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


# ---- scenarios -----------------------------------------------------------------------------

Narrator = Callable[[str], None]


def _say(narrate: Narrator, pause: float, text: str) -> None:
    narrate(text)
    if pause:
        time.sleep(pause)


def scenario_without_avcs(workdir: Path, narrate: Narrator = print) -> dict:
    """Same tasks, no coordination. Integration happens at the end, in arrival order."""
    gh = GitHubSim(workdir)
    gh.create()
    repos = {name: gh.clone(name) for name, _ in AGENTS}
    a, b, c = repos["asha"], repos["ben"], repos["cara"]
    for name, repo in repos.items():
        git(repo, "checkout", "-q", "-b", f"{name}-work")
    write(a, "sample_app/auth.py", ASHA_AUTH)
    write(a, "sample_app/user.py", ASHA_USER)
    commit(a, "Read the token from the request")
    write(b, "sample_app/tasks.py", BEN_TASKS_UNAWARE)
    write(b, "sample_app/models.py", ben_models(read(b, "sample_app/models.py")))
    commit(b, "Task due dates")
    write(c, "sample_app/auth.py", cara_auth(read(c, "sample_app/auth.py")))
    commit(c, "Reject blank tokens")
    for name, repo in repos.items():
        gh.push(repo, f"{name}-work")

    integrator = gh.clone("integrator")
    conflicts, conflicted_files, merged = 0, [], []
    for number, (name, _) in enumerate(AGENTS, start=1):
        if gh.merge_pr(integrator, f"{name}-work", number):
            merged.append(name)
        else:
            conflicts += 1
            conflicted_files.append("sample_app/auth.py")
            narrate(f"[baseline] merge conflict integrating {name}-work")
    git(integrator, "fetch", "-q", "origin")
    git(integrator, "reset", "-q", "--hard", "origin/main")
    green = run_tests(integrator)
    narrate(f"[baseline] merged {merged}; tests {'GREEN' if green else 'RED'}")
    return {"mode": "without_avcs", "merge_conflicts": conflicts, "conflicted_files": conflicted_files,
            "work_at_risk_files": len(conflicted_files), "branches_merged": merged, "tests_green": green,
            "collisions_prevented": 0, "notices_delivered": 0, "verify_blocks": 0,
            "fixups_needed": (0 if green else 1) + conflicts}


def scenario_with_avcs(workdir: Path, server_url: str, tokens: dict[str, str], project: str,
                       webhook_secret: str, narrate: Narrator = print, pause: float = 0.0) -> dict:
    gh = GitHubSim(workdir, server_url, webhook_secret)
    gh.create()
    repos = {name: gh.clone(name) for name, _ in AGENTS}
    clients = {name: AvcsClient(server_url, tokens[name], project, tool, label=f"{name}-work", timeout=60)
               for name, tool in AGENTS}
    a, b, c = repos["asha"], repos["ben"], repos["cara"]
    for name, repo in repos.items():
        git(repo, "checkout", "-q", "-b", f"{name}-work")
    base = git(a, "rev-parse", "HEAD").stdout.strip()
    stats = {"collisions_prevented": 0, "notices_delivered": 0, "verify_blocks": 0}

    def claim(name: str, paths: list[str], intent: str, mode: str = "exclusive") -> dict:
        return clients[name].claim(paths, intent, mode=mode, branch=f"{name}-work", base_sha=base)

    _say(narrate, pause, "Setup: three agents from three tools connect.")
    for client in clients.values():
        client.ensure_session()
        client.ledger()

    _say(narrate, pause, "Asha (codex) claims auth.py and user.py to switch auth to the request object.")
    claim("asha", ["sample_app/auth.py", "sample_app/user.py"], "Read the bearer token from the request")

    _say(narrate, pause, "Ben (claude_code) heads for auth.py too...")
    res = claim("ben", ["sample_app/auth.py"], "Add due dates (touching auth)")
    if res["status"] == "contested":
        stats["collisions_prevented"] += 1
        holder = res["conflicts"][0]["held_by"]
        _say(narrate, pause, f"...contested: held by {holder['human']} ({holder['tool']}): "
                             f"{res['conflicts'][0]['intent']}. Ben picks non-overlapping work.")
    claim("ben", ["sample_app/tasks.py"], "Add due dates to tasks")
    claim("ben", ["sample_app/auth.py"], "Depends on get_current_user", mode="shared")

    _say(narrate, pause, "Asha declares the get_current_user signature change before committing.")
    clients["asha"].declare("sample_app.auth.get_current_user", "signature",
                            "get_current_user(token: str) -> User", "get_current_user(request: Request) -> User",
                            branch="asha-work")
    write(a, "sample_app/auth.py", ASHA_AUTH)
    write(a, "sample_app/user.py", ASHA_USER)
    commit(a, "Read the token from the request")
    gh.push(a, "asha-work")

    notices = []
    for _ in range(40):  # the blast radius is computed in the background
        notices = clients["ben"].inbox()
        if notices:
            break
        time.sleep(0.25)
    stats["notices_delivered"] += len(notices)
    adapted = any(n["kind"] == "contract_change" for n in notices)
    _say(narrate, pause, f"Ben's inbox: {[n['payload']['summary'] for n in notices] or 'empty'}. "
                         f"{'He adapts to the new signature.' if adapted else 'No notice: he keeps the old call.'}")
    write(b, "sample_app/tasks.py", BEN_TASKS_ADAPTED if adapted else BEN_TASKS_UNAWARE)
    write(b, "sample_app/models.py", ben_models(read(b, "sample_app/models.py")))  # an undeclared edit
    commit(b, "Task due dates")
    gh.push(b, "ben-work")

    _say(narrate, pause, "Cara (opencode) claims README.md but also edits auth.py without a claim.")
    claim("cara", ["README.md"], "Document the API")
    write(c, "README.md", read(c, "README.md") + "\nUse `Authorization: Bearer <token>`.\n")
    write(c, "sample_app/auth.py", cara_auth(read(c, "sample_app/auth.py")))
    commit(c, "Docs and blank-token check")
    changed = git(c, "diff", "--name-only", f"{base}...HEAD").stdout.split()
    verdict = clients["cara"].verify("cara-work", changed, ci=False)
    if not verdict["ok"]:
        stats["verify_blocks"] += 1
        _say(narrate, pause, "verify BLOCKS Cara: " + "; ".join(v["message"] for v in verdict["violations"]))
    _say(narrate, pause, "Cara bypasses her hook with --no-verify; the forecast matrix shows the clash.")
    gh.push(c, "cara-work")
    time.sleep(1.0)
    forecast = clients["asha"]._request("GET", "/forecast", params={"project": project})

    ci_cara = clients["cara"].verify("cara-work", changed, ci=True)  # the PR check on Cara's branch
    _say(narrate, pause, f"CI on Cara's PR: {'BLOCKED' if not ci_cara['ok'] else 'passed'}. "
                         "A human merges Asha's and Ben's PRs.")
    integrator = gh.clone("integrator")
    conflicts = 0
    merged = []
    for number, name in enumerate(["asha", "ben"], start=1):
        if gh.merge_pr(integrator, f"{name}-work", number):
            merged.append(name)
        else:
            conflicts += 1
    gh.delete_branch("cara-work")
    git(integrator, "fetch", "-q", "origin")
    git(integrator, "reset", "-q", "--hard", "origin/main")
    green = run_tests(integrator)
    agents = clients["asha"]._request("GET", "/agents", params={"project": project})
    _say(narrate, pause, f"Integrated {merged}; tests {'GREEN' if green else 'RED'}.")
    for client in clients.values():
        client.close()
    return {"mode": "with_avcs", "merge_conflicts": conflicts, "conflicted_files": [],
            "work_at_risk_files": 0, "branches_merged": merged, "tests_green": green,
            "ci_blocked_cara": not ci_cara["ok"], "forecast": forecast["pairs"],
            "honesty": {a["human"]: a["honesty_score"] for a in agents},
            "fixups_needed": (0 if green else 1) + conflicts, **stats}


# ---- bootstrap and CLI ----------------------------------------------------------------------

def bootstrap(db_path: Path, project: str, repo_url: str) -> dict[str, str]:
    """Register the project and humans directly in the server database. Prints nothing."""
    from server.config import Settings
    from server.services import auth_service, project_service
    from server.services.common import ServiceContext
    from server.storage.sqlite_repo import SqliteStorage

    storage = SqliteStorage(db_path)
    storage.migrate()
    ctx = ServiceContext(storage=storage, settings=Settings())
    project_service.upsert_project(ctx, project, repo_url=repo_url, default_branch="main", config={
        "lease_seconds": 1800, "require_claim": False,
        "protected": ["package-lock.json", "poetry.lock", "db/schema.sql", ".github/workflows/"]})
    tokens = {}
    for name in [n for n, _ in AGENTS] + ["admin"]:
        with storage.read() as uow:
            exists = uow.humans.get_by_name(name) is not None
        tokens[name] = (auth_service.rotate_token(ctx, name) if exists
                        else auth_service.create_human(ctx, name, is_admin=(name == "admin"))[1])
    return tokens


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default=os.environ.get("AVCS_SERVER_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--project", default="demo")
    parser.add_argument("--workdir", type=Path, default=None, help="Defaults to a new temporary folder")
    parser.add_argument("--webhook-secret", default=os.environ.get("AVCS_WEBHOOK_SECRET", ""))
    parser.add_argument("--bootstrap", action="store_true", help="Create project and humans in AVCS_DB_PATH")
    parser.add_argument("--tokens", type=Path, help="JSON file {asha:..., ben:..., cara:...}")
    parser.add_argument("--pause", type=float, default=0.0, help="Seconds to pause between steps (live demo)")
    args = parser.parse_args()
    if not args.webhook_secret:
        parser.error("--webhook-secret (or AVCS_WEBHOOK_SECRET) must match the server's secret")
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="avcs-demo-"))
    gh_origin = workdir / "origin.git"
    if args.bootstrap:
        tokens = bootstrap(Path(os.environ.get("AVCS_DB_PATH", "data/avcs.db")), args.project, str(gh_origin))
        print(f"Dashboard admin token (shown once): {tokens['admin']}")
    elif args.tokens:
        tokens = json.loads(args.tokens.read_text(encoding="utf-8"))
    else:
        parser.error("use --bootstrap or --tokens")
    result = scenario_with_avcs(workdir, args.server.rstrip("/"), tokens, args.project, args.webhook_secret,
                                pause=args.pause)
    print(json.dumps({k: v for k, v in result.items() if k != "forecast"}, indent=2))
    print(f"Working repositories: {workdir}")


if __name__ == "__main__":
    main()
