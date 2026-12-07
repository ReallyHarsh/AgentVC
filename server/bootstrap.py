"""One-command bootstrap for local demos (Addendum §4.2).

Creates a default admin, demo humans (asha, ben, cara), and registers a project
in the database, printing ready-to-paste environment exports.

Usage:
    python -m server.bootstrap --project demo --repo-url demo/sample_app
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from server.config import Settings
from server.services import auth_service, project_service
from server.services.common import ServiceContext
from server.storage.sqlite_repo import SqliteStorage

DEFAULT_HUMANS = ("asha", "ben", "cara")


def bootstrap_db(
    db_path: Path,
    project_id: str = "demo",
    repo_url: str | None = None,
    default_branch: str = "main",
    humans: tuple[str, ...] = DEFAULT_HUMANS,
    protected: list[str] | None = None,
) -> dict[str, str]:
    """Create/refresh admin + demo humans and upsert the project. Returns {name: token}."""
    storage = SqliteStorage(db_path)
    storage.migrate()
    ctx = ServiceContext(storage=storage, settings=Settings.from_env())
    project_service.upsert_project(
        ctx,
        project_id,
        repo_url=repo_url,
        default_branch=default_branch,
        config={
            "lease_seconds": 1800,
            "require_claim": False,
            "protected": protected if protected is not None else [
                "package-lock.json", "poetry.lock", "db/schema.sql", ".github/workflows/",
            ],
        },
    )
    tokens: dict[str, str] = {}
    for name in list(humans) + ["admin"]:
        with storage.read() as uow:
            exists = uow.humans.get_by_name(name) is not None
        tokens[name] = (
            auth_service.rotate_token(ctx, name)
            if exists
            else auth_service.create_human(ctx, name, is_admin=(name == "admin"))[1]
        )
    return tokens


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap an AgentVCS database for local demos.")
    parser.add_argument("--db-path", type=Path, default=Path(os.environ.get("AVCS_DB_PATH", "data/avcs.db")))
    parser.add_argument("--project", default="demo")
    parser.add_argument("--repo-url", default=None)
    parser.add_argument("--default-branch", default="main")
    args = parser.parse_args()

    tokens = bootstrap_db(args.db_path, args.project, args.repo_url, args.default_branch)
    print(f"Bootstrapped project {args.project!r} in {args.db_path}")
    for name, token in tokens.items():
        print(f"# {name}{' (admin)' if name == 'admin' else ''}")
        print(f"export AVCS_TOKEN={token}  # PowerShell: $env:AVCS_TOKEN=\"{token}\"")


if __name__ == "__main__":
    main()
