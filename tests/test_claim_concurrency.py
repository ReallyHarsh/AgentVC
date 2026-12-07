"""Many parallel claim attempts on the same path: exactly one is granted."""

from __future__ import annotations

import threading
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from server.config import Settings
from server.services import claim_service
from server.services.claim_service import ClaimInput
from server.services.common import Caller, ServiceContext
from server.storage.sqlite_repo import SqliteStorage

N_THREADS = 40
N_PROCESSES = 8


def test_parallel_threads_exactly_one_granted(world):
    callers = [world.agent(f"h{i}", label=f"t{i}") for i in range(N_THREADS)]
    barrier = threading.Barrier(N_THREADS)
    results: list[str] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def attempt(caller):
        try:
            barrier.wait()
            res = claim_service.claim(world.ctx, caller,
                                      ClaimInput(paths=["src/hot.py"], intent="race", branch=caller.label))
            with lock:
                results.append(res["status"])
        except BaseException as exc:  # pragma: no cover - surfaced by the assert below
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=attempt, args=(c,)) for c in callers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert results.count("granted") == 1
    assert results.count("contested") == N_THREADS - 1
    with world.storage.read() as uow:
        active = uow.claims.list(world.project, statuses=("active",))
    assert len(active) == 1


def _claim_in_process(db_path: str, caller_fields: dict) -> str:
    storage = SqliteStorage(db_path)
    ctx = ServiceContext(storage=storage, settings=Settings(start_worker=False))
    caller = Caller(**caller_fields)
    return claim_service.claim(ctx, caller, ClaimInput(paths=["src/sub/"], intent="race",
                                                       branch=caller.label))["status"]


def test_parallel_processes_exactly_one_granted(world):
    callers = [world.agent(f"p{i}", label=f"p{i}") for i in range(N_PROCESSES)]
    db = str(Path(world.storage.path))
    with ProcessPoolExecutor(max_workers=N_PROCESSES) as pool:
        futures = [pool.submit(_claim_in_process, db, c.__dict__) for c in callers]
        statuses = [f.result() for f in futures]
    assert statuses.count("granted") == 1, statuses
    assert statuses.count("contested") == N_PROCESSES - 1
