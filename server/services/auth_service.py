"""Human tokens: issued by an admin, stored only as SHA-256 hashes."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from server.services.common import Caller, Invalid, ServiceContext, Unauthorized, new_id
from server.storage.interfaces import Human

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
TOKEN_PREFIX = "avcs_"
AGENT_TOKEN_PREFIX = "avcs_pk_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def new_agent_token() -> str:
    return AGENT_TOKEN_PREFIX + secrets.token_urlsafe(32)


def create_human(ctx: ServiceContext, name: str, is_admin: bool = False) -> tuple[Human, str]:
    """Create a human and return it with its plaintext token (shown once, never stored)."""
    if not NAME_RE.match(name):
        raise Invalid("name must be 1-64 chars of letters, digits, '.', '_' or '-'")
    token = new_token()
    with ctx.storage.write() as uow:
        if uow.humans.get_by_name(name):
            raise Invalid(f"human {name!r} already exists")
        human = Human(new_id("h"), name, hash_token(token), is_admin, ctx.now())
        uow.humans.add(human)
    return human, token


def rotate_token(ctx: ServiceContext, name: str) -> str:
    token = new_token()
    with ctx.storage.write() as uow:
        human = uow.humans.get_by_name(name)
        if human is None:
            raise Invalid(f"human {name!r} not found")
        uow.humans.set_token_hash(human.id, hash_token(token))
    return token


def authenticate(ctx: ServiceContext, token: str | None) -> Caller:
    if not token:
        raise Unauthorized("missing bearer token")
    digest = hash_token(token.strip())
    with ctx.storage.read() as uow:
        human = uow.humans.get_by_token_hash(digest)
        if human is not None:
            # The lookup is by hash; compare again in constant time as a belt-and-braces check.
            if not hmac.compare_digest(human.token_hash, digest):
                raise Unauthorized("invalid token")
            if human.revoked_at:
                raise Unauthorized(f"access for {human.name} has been revoked by an admin")
            return Caller(human_id=human.id, human_name=human.name, is_admin=human.is_admin)

        at = uow.agent_tokens.get(digest)
        if at is None or not hmac.compare_digest(at.token_hash, digest):
            raise Unauthorized("invalid token")
        if at.revoked_at:
            raise Unauthorized("agent token has been revoked")
        agent = uow.agents.get(at.agent_id)
        owner = uow.humans.get(at.human_id)
        if agent is None or owner is None:
            raise Unauthorized("invalid token")
        if owner.revoked_at:
            raise Unauthorized(f"access for {owner.name} has been revoked by an admin")
        if agent.revoked_at:
            raise Unauthorized(f"agent session {agent.id} has been revoked by an admin")
        return Caller(
            human_id=owner.id,
            human_name=owner.name,
            is_admin=False,
            agent_id=agent.id,
            project_id=at.project_id,
            tool=agent.tool,
            label=agent.label,
            paused=bool(agent.paused_at),
        )


def default_admin_caller(ctx: ServiceContext) -> Caller:
    """Return (or create) the local 'admin' user when AVCS_DEV_NO_AUTH is enabled."""
    with ctx.storage.write() as uow:
        human = uow.humans.get_by_name("admin")
        if human is None:
            human = Human(new_id("h"), "admin", hash_token(new_token()), True, ctx.now())
            uow.humans.add(human)
    return Caller(human_id=human.id, human_name=human.name, is_admin=human.is_admin)
