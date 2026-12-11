"""`avcs-admin`: operator commands run on the server machine against the database.

Issues human tokens (shown once, stored as hashes) and registers projects with their
`.avcs/config.yml` settings (lease, require_claim, protected paths).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
import yaml

from server.config import Settings
from server.services import access_service, auth_service, project_service
from server.services.common import ServiceContext, ServiceError
from server.storage.sqlite_repo import SqliteStorage

app = typer.Typer(help="AgentVCS server administration.", no_args_is_help=True, add_completion=False)


def _ctx() -> ServiceContext:
    settings = Settings.from_env()
    storage = SqliteStorage(settings.db_path)
    storage.migrate()
    return ServiceContext(storage=storage, settings=settings)


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ServiceError as exc:
        typer.secho(exc.message, err=True, fg=typer.colors.RED)
        raise typer.Exit(1)


@app.command("add-human")
def add_human(name: str, admin: bool = typer.Option(False, "--admin", help="May force, approve and release others")):
    """Create a human and print their token once."""
    human, token = _run(auth_service.create_human, _ctx(), name, admin)
    typer.echo(f"Created {human.name} ({'admin' if human.is_admin else 'member'}).")
    typer.echo(f"Token (shown once, store it safely): {token}")


@app.command("rotate-token")
def rotate_token(name: str):
    """Issue a new token for a human; the old one stops working."""
    token = _run(auth_service.rotate_token, _ctx(), name)
    typer.echo(f"New token for {name} (shown once): {token}")


@app.command("list-humans")
def list_humans():
    with _ctx().storage.read() as uow:
        for h in uow.humans.list():
            status = f"revoked {h.revoked_at} by {h.revoked_by}" if h.revoked_at else "active"
            typer.echo(f"{h.name}\t{'admin' if h.is_admin else 'member'}\t{h.created_at}\t{status}")


@app.command("revoke-human")
def revoke_human(name: str, reason: Optional[str] = typer.Option(None, "--reason", help="Shown on the dashboard")):
    """Revoke a human's access: their token stops working and their live claims are abandoned."""
    result = _run(access_service.operator_revoke_human, _ctx(), name, reason)
    typer.echo(f"Revoked {name}; abandoned {len(result['released_claims'])} claim(s).")


@app.command("restore-human")
def restore_human(name: str):
    """Restore a revoked human's existing token (use rotate-token too if it may have leaked)."""
    _run(access_service.operator_restore_human, _ctx(), name)
    typer.echo(f"Restored {name}.")


@app.command("add-project")
def add_project(
    project_id: str,
    repo_url: Optional[str] = typer.Option(None, "--repo-url", help="Clone URL used for the read-only mirror"),
    default_branch: Optional[str] = typer.Option(None, "--default-branch"),
    config: Optional[Path] = typer.Option(None, "--config", help="Path to the repo's .avcs/config.yml"),
):
    """Create or update a project. `--config` loads lease, require_claim and protected paths."""
    data = {}
    if config:
        data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            typer.secho("config must be a YAML mapping", err=True, fg=typer.colors.RED)
            raise typer.Exit(1)
        default_branch = default_branch or data.get("default_branch")
    data = {k: data[k] for k in ("lease_seconds", "require_claim", "protected") if k in data}
    project = _run(project_service.upsert_project, _ctx(), project_id, repo_url, default_branch, data)
    typer.echo(f"Project {project.id}: repo={project.repo_url or '-'} default_branch={project.default_branch} "
               f"config={project.config}")


@app.command("list-projects")
def list_projects():
    with _ctx().storage.read() as uow:
        for p in uow.projects.list():
            protected = [x.pattern for x in uow.policies.list(p.id)]
            typer.echo(f"{p.id}\trepo={p.repo_url or '-'}\tprotected={protected}\tconfig={p.config}")


if __name__ == "__main__":
    app()
