"""Merge forecast matrix (README 11.1): `git merge-tree` across active, pushed branches."""

from __future__ import annotations

import itertools
import logging
import time
from typing import Any

from server.gitmirror import GitError, GitMirror, valid_branch
from server.services import event_service, project_service
from server.services.common import ServiceContext
from server.storage.interfaces import Forecast

log = logging.getLogger("avcs.forecast")


def predict(mirror: GitMirror, project_id: str, a: str, b: str) -> tuple[str, list[str]]:
    """Return (result, files) with result in clean | same_file_clean | conflict | unknown."""
    try:
        if not (mirror.has_branch(project_id, a) and mirror.has_branch(project_id, b)):
            return "unknown", []
        ra, rb = f"refs/heads/{a}", f"refs/heads/{b}"
        proc = mirror.run_bytes(
            project_id, "merge-tree", "--write-tree", "--name-only", "-z", "--no-messages", "--", ra, rb,
            check=False,
        )
        if proc.returncode == 1:
            segment = (proc.stdout or b"").split(b"\x00\x00", 1)[0]
            parts = segment.split(b"\x00")[1:]
            files = [p.decode("utf-8", errors="replace").strip() for p in parts if p.strip()]
            return "conflict", sorted(set(files))
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:300]
            log.warning("merge-tree %s %s failed: %s", a, b, err)
            return "unknown", []
        base = mirror.merge_base(project_id, ra, rb)
        if not base:
            return "clean", []
        same = set(mirror.changed_files(project_id, base, ra)) & set(mirror.changed_files(project_id, base, rb))
        return ("same_file_clean", sorted(same)) if same else ("clean", [])
    except (GitError, OSError) as exc:
        log.warning("forecast %s/%s failed: %s", a, b, exc)
        return "unknown", []


def forecast_branches(ctx: ServiceContext, project_id: str) -> list[str]:
    """Branches with active claims; only pushed branches can be forecast."""
    with ctx.storage.read() as uow:
        claims = uow.claims.list(project_id, statuses=("active",))
    return sorted({c.branch for c in claims if c.branch and valid_branch(c.branch)})


class Throttle:
    def __init__(self, seconds: float):
        self.seconds = seconds
        self._last: dict[tuple, float] = {}

    def ready(self, key: tuple) -> bool:
        now = time.monotonic()
        if now - self._last.get(key, -1e9) < self.seconds:
            return False
        self._last[key] = now
        return True


def update(ctx: ServiceContext, mirror: GitMirror, project_id: str, changed_branch: str | None = None,
           throttle: Throttle | None = None) -> list[dict[str, Any]]:
    """Recompute pairs (only those involving `changed_branch` when given). Emits on change."""
    branches = [b for b in forecast_branches(ctx, project_id) if mirror.has_branch(project_id, b)]
    updated = []
    for a, b in itertools.combinations(branches, 2):
        if changed_branch and changed_branch not in (a, b):
            continue
        if throttle and not throttle.ready((project_id, a, b)):
            continue
        result, files = predict(mirror, project_id, a, b)
        with ctx.storage.write() as uow:
            now = ctx.now()
            previous = uow.forecasts.get(project_id, a, b)
            uow.forecasts.upsert(Forecast(project_id, a, b, result, files, now))
            if previous is None or previous.result != result or previous.files != files:
                event_service.emit(uow, now, project_id, "forecast.updated",
                                   {"branch_a": a, "branch_b": b, "result": result, "files": files})
        updated.append({"branch_a": a, "branch_b": b, "result": result, "files": files})
    return updated


def matrix(ctx: ServiceContext, project_id: str) -> dict[str, Any]:
    with ctx.storage.read() as uow:
        project_service.get_project(uow, project_id)
        rows = uow.forecasts.list(project_id)
    branches = forecast_branches(ctx, project_id)
    live = set(branches)
    cells = [{"branch_a": f.branch_a, "branch_b": f.branch_b, "result": f.result, "files": f.files,
              "computed_at": f.computed_at}
             for f in rows if f.branch_a in live and f.branch_b in live]
    return {"branches": branches, "pairs": cells,
            "note": "Only pushed branches are forecast; unpushed work is invisible to the matrix."}
