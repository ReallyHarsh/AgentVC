from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from server.config import Settings
from server.services import agent_service, auth_service, project_service
from server.services.common import Caller, ServiceContext
from server.storage.sqlite_repo import SqliteStorage


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class World:
    """A migrated database, a project and helpers to create humans and agent sessions."""

    def __init__(self, tmp_path, protected=None, require_claim=False, lease_seconds=1800):
        self.clock = FakeClock()
        self.storage = SqliteStorage(tmp_path / "avcs.db")
        self.storage.migrate()
        self.ctx = ServiceContext(storage=self.storage, settings=Settings(start_worker=False),
                                  clock=self.clock)
        self.project = "demo"
        project_service.upsert_project(self.ctx, self.project, config={
            "lease_seconds": lease_seconds, "require_claim": require_claim,
            "protected": protected or [],
        })
        self.tokens: dict[str, str] = {}

    def human(self, name: str, admin: bool = False) -> Caller:
        if name not in self.tokens:
            _, token = auth_service.create_human(self.ctx, name, is_admin=admin)
            self.tokens[name] = token
        return auth_service.authenticate(self.ctx, self.tokens[name])

    def agent(self, name: str, tool: str = "custom", label: str | None = None, admin: bool = False) -> Caller:
        caller = self.human(name, admin=admin)
        session = agent_service.register_session(self.ctx, caller, self.project, tool, label)
        return agent_service.resolve_agent(self.ctx, caller, session["agent_id"])

    def events(self, since: int = 0):
        with self.storage.read() as uow:
            return uow.events.since(self.project, since, 10000)

    def event_types(self):
        return [e.type for e in self.events()]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path, protected=["package-lock.json", "db/schema.sql", ".github/workflows/"])


class LiveServer:
    """Uvicorn on a free localhost port in a background thread, sharing the World's context."""

    def __init__(self, world: World, inline_analysis: bool = True, webhook_secret: str = ""):
        import socket
        import threading

        import uvicorn

        from server.main import create_app

        from dataclasses import replace

        world.ctx.settings = replace(world.ctx.settings, webhook_secret=webhook_secret,
                                     mirror_dir=world.storage.path.parent / "mirrors")
        self.app = create_app(ctx=world.ctx, inline_analysis=inline_analysis)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        import time
        deadline = time.time() + 15
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("live server did not start")
            time.sleep(0.05)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(10)


@pytest.fixture
def live(world):
    server = LiveServer(world, webhook_secret="test-secret")
    yield server
    server.stop()


@pytest.fixture
def repos(tmp_path):
    from tests.fixtures.gitrepo import SAMPLE_FILES, RepoPair
    return RepoPair(tmp_path / "git", SAMPLE_FILES)
