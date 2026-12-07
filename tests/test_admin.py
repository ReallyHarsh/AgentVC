"""`avcs-admin`: humans, tokens and projects managed directly on the server database."""

from __future__ import annotations

import re

import pytest
from typer.testing import CliRunner

from server.manage import app
from server.services import auth_service
from server.services.common import ServiceContext, Unauthorized
from server.config import Settings
from server.storage.sqlite_repo import SqliteStorage

runner = CliRunner()
TOKEN_RE = re.compile(r"(avcs_[A-Za-z0-9_-]+)")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "admin.db"
    monkeypatch.setenv("AVCS_DB_PATH", str(path))
    monkeypatch.setenv("AVCS_MIRROR_DIR", str(tmp_path / "mirrors"))
    storage = SqliteStorage(path)
    storage.migrate()
    return ServiceContext(storage=storage, settings=Settings.from_env())


def admin(*args):
    return runner.invoke(app, list(args), catch_exceptions=False)


def test_add_human_rotate_and_list(db):
    r = admin("add-human", "asha", "--admin")
    assert r.exit_code == 0 and "admin" in r.output
    first = TOKEN_RE.search(r.output).group(1)
    assert auth_service.authenticate(db, first).is_admin is True
    with db.storage.read() as uow:
        assert first not in uow.humans.get_by_name("asha").token_hash  # only the hash is stored
    assert admin("add-human", "asha").exit_code == 1  # duplicate name
    assert admin("add-human", "bad name!").exit_code == 1

    r = admin("rotate-token", "asha")
    second = TOKEN_RE.search(r.output).group(1)
    assert second != first
    with pytest.raises(Unauthorized):
        auth_service.authenticate(db, first)
    assert auth_service.authenticate(db, second).human_name == "asha"
    assert "asha\tadmin" in admin("list-humans").output


def test_add_project_loads_config_policy(db, tmp_path):
    config = tmp_path / "config.yml"
    config.write_text("server_url: http://x\nproject: demo\nlease_seconds: 600\nrequire_claim: true\n"
                      "protected:\n  - poetry.lock\n  - .github/workflows/\n", encoding="utf-8")
    r = admin("add-project", "demo", "--repo-url", "https://github.com/o/r.git", "--config", str(config))
    assert r.exit_code == 0, r.output
    out = admin("list-projects").output
    assert "demo" in out and "poetry.lock" in out and ".github/workflows/" in out
    with db.storage.read() as uow:
        project = uow.projects.get("demo")
    assert project.config["lease_seconds"] == 600 and project.config["require_claim"] is True

    bad = tmp_path / "bad.yml"
    bad.write_text("protected:\n  - ../escape\n", encoding="utf-8")
    assert admin("add-project", "demo", "--config", str(bad)).exit_code == 1
