"""Background analysis worker. Failures are logged and never affect claims."""

from __future__ import annotations

import ast
import logging
import posixpath
import queue
import threading
import time
from typing import Any

from server.analysis import blast_radius, forecast, honesty
from server.gitmirror import GitError, GitMirror
from server.services import contract_service
from server.services.common import ServiceContext
from server.services.paths import is_dir_prefix, overlaps
from server.storage.interfaces import ClaimPath

log = logging.getLogger("avcs.worker")


class AnalysisRunner:
    """Runs analysis jobs. `enqueue` here runs inline; `AnalysisWorker` runs them on a thread."""

    def __init__(self, ctx: ServiceContext, mirror: GitMirror, raise_errors: bool = False):
        self.ctx = ctx
        self.mirror = mirror
        self.raise_errors = raise_errors
        self.throttle = forecast.Throttle(ctx.settings.forecast_throttle_seconds)

    def enqueue(self, job: str, **kwargs: Any) -> None:
        self.run_job(job, **kwargs)

    def _project(self, project_id: str):
        with self.ctx.storage.read() as uow:
            return uow.projects.get(project_id)

    def _sync(self, project, force: bool = False) -> bool:
        try:
            return self.mirror.sync(project.id, project.repo_url, force=force)
        except (GitError, OSError) as exc:
            log.warning("mirror sync for %s failed: %s", project.id, exc)
            return self.mirror.exists(project.id)

    def run_job(self, job: str, **kw: Any) -> Any:
        try:
            project = self._project(kw["project_id"])
            if project is None:
                return None
            if job == "blast":
                return self._blast(project, kw["contract_id"])
            if job == "push":
                self._sync(project, force=True)
                result = forecast.update(self.ctx, self.mirror, project.id, changed_branch=kw["branch"],
                                         throttle=None)
                honesty.score_branch(self.ctx, self.mirror, project.id, kw["branch"])
                return result
            if job == "honesty":
                self._sync(project)
                return honesty.score_claim(self.ctx, self.mirror, project.id, kw["claim_id"])
            if job == "deps":
                return self._deps(project, kw["claim_id"])
            if job == "refresh":
                self._sync(project, force=kw.get("force", False))
                result = forecast.update(self.ctx, self.mirror, project.id, throttle=self.throttle)
                for branch in forecast.forecast_branches(self.ctx, project.id):
                    honesty.score_branch(self.ctx, self.mirror, project.id, branch)
                return result
            log.warning("unknown analysis job %s", job)
        except Exception:
            log.exception("analysis job %s %s failed", job, kw)
            if self.raise_errors:
                raise
        return None

    def _blast(self, project, contract_id: str):
        with self.ctx.storage.read() as uow:
            contract = uow.contracts.get(contract_id)
        if contract is None:
            return None
        self._sync(project)
        files, ref, method, error = blast_radius.compute(
            self.mirror, project.id, project.repo_url, contract.branch, project.default_branch,
            contract.target, contract.kind)
        return contract_service.apply_blast(self.ctx, contract_id, files, ref, method, error)

    def _deps(self, project, claim_id: str) -> list[str]:
        """Best-effort: attach implicit `shared` paths for local Python imports of an exclusive claim."""
        with self.ctx.storage.read() as uow:
            claim = uow.claims.get(claim_id)
        if claim is None or claim.status != "active":
            return []
        if not self._sync(project) or not self.mirror.exists(project.id):
            return []
        ref = None
        if claim.branch and self.mirror.has_branch(project.id, claim.branch):
            ref = f"refs/heads/{claim.branch}"
        elif self.mirror.has_branch(project.id, project.default_branch):
            ref = f"refs/heads/{project.default_branch}"
        if ref is None:
            return []
        repo_files = set(self.mirror.list_files(project.id, ref))
        py_claimed = [
            cp.path for cp in claim.paths
            if cp.mode == "exclusive" and cp.path.endswith(".py") and cp.path in repo_files
        ]
        if not py_claimed:
            return []
        imported_files: set[str] = set()
        for src_path in py_claimed:
            source = self.mirror.read_blob(project.id, ref, src_path)
            if source is None:
                continue
            imported_files |= _resolve_local_imports(source, src_path, repo_files)
        if not imported_files:
            return []
        with self.ctx.storage.write() as uow:
            current = uow.claims.get(claim_id)
            if current is None or current.status != "active":
                return []
            existing_paths = [cp.path for cp in current.paths]
            added = sorted(f for f in imported_files if not any(overlaps(e, f) for e in existing_paths))
            if not added:
                return []
            updated_paths = list(current.paths) + [ClaimPath(p, "inferred_shared") for p in added]
            updated_paths.sort(key=lambda cp: cp.path)
            uow.claims.set_paths(current.id, updated_paths)
            return added


def _resolve_local_imports(source: str, src_path: str, repo_files: set[str]) -> set[str]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    pkg_parts = posixpath.dirname(src_path).split("/") if "/" in src_path else []
    candidates: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                candidates.add(alias.name.replace(".", "/"))
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").replace(".", "/")
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)] if node.level - 1 <= len(pkg_parts) else []
                prefix = "/".join([*base, mod]) if mod else "/".join(base)
                if prefix:
                    candidates.add(prefix)
                for alias in node.names:
                    sub = f"{prefix}/{alias.name}" if prefix else alias.name
                    candidates.add(sub)
            elif mod:
                candidates.add(mod)
                for alias in node.names:
                    candidates.add(f"{mod}/{alias.name}")
    resolved: set[str] = set()
    for mod_path in candidates:
        for option in (f"{mod_path}.py", f"{mod_path}/__init__.py"):
            if option in repo_files and not is_dir_prefix(option) and option != src_path:
                resolved.add(option)
    return resolved


class AnalysisWorker(AnalysisRunner):
    """Queue-backed thread plus a timer that refreshes mirrors and forecasts."""

    def __init__(self, ctx: ServiceContext, mirror: GitMirror):
        super().__init__(ctx, mirror)
        self._queue: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="avcs-analysis", daemon=True)
        self._last_timer = 0.0

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._thread.join(timeout)

    def enqueue(self, job: str, **kwargs: Any) -> None:
        self._queue.put((job, kwargs))

    def idle(self) -> bool:
        return self._queue.unfinished_tasks == 0

    def _timer_due(self) -> bool:
        interval = self.ctx.settings.mirror_refresh_seconds
        return interval > 0 and time.monotonic() - self._last_timer >= interval

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job, kw = self._queue.get(timeout=1.0)
            except queue.Empty:
                if self._timer_due():
                    self._last_timer = time.monotonic()
                    self._timer_tick()
                continue
            try:
                self.run_job(job, **kw)
            finally:
                self._queue.task_done()

    def _timer_tick(self) -> None:
        try:
            with self.ctx.storage.read() as uow:
                projects = [p for p in uow.projects.list() if p.repo_url]
        except Exception:
            log.exception("timer could not list projects")
            return
        for project in projects:
            self.run_job("refresh", project_id=project.id, force=True)
