"""Shared FastAPI dependencies: service context and authentication."""

from __future__ import annotations

from fastapi import Depends, Header, Request

from server.services import agent_service, auth_service
from server.services.common import Caller, Forbidden, Invalid, ServiceContext

COOKIE_NAME = "avcs_token"
AGENT_HEADER = "X-AVCS-Agent"
CSRF_HEADER = "X-AVCS-CSRF"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_ctx(request: Request) -> ServiceContext:
    return request.app.state.ctx


def current_human(
    request: Request,
    ctx: ServiceContext = Depends(get_ctx),
    authorization: str | None = Header(default=None),
) -> Caller:
    """Bearer token, or the dashboard's HttpOnly cookie.

    SameSite=Strict still sends the cookie from other origins of the same site (another port
    on the same host, a sibling subdomain), so cookie-authenticated state changes must also
    carry CSRF_HEADER. Cross-origin pages cannot add a custom header without a CORS preflight,
    and this app allows no cross-origin requests.
    """
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if token is None:
        token = request.cookies.get(COOKIE_NAME)
        if token and request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
            raise Forbidden(f"cookie-authenticated requests must send the {CSRF_HEADER}: 1 header")
    return auth_service.authenticate(ctx, token)


def current_agent(
    caller: Caller = Depends(current_human),
    ctx: ServiceContext = Depends(get_ctx),
    x_avcs_agent: str | None = Header(default=None),
) -> Caller:
    """An agent-scoped call. Resolving the agent is also the lease heartbeat."""
    if not x_avcs_agent:
        raise Invalid(f"this endpoint needs the {AGENT_HEADER} header from POST /agents/session")
    return agent_service.resolve_agent(ctx, caller, x_avcs_agent.strip())


def optional_agent(
    caller: Caller = Depends(current_human),
    ctx: ServiceContext = Depends(get_ctx),
    x_avcs_agent: str | None = Header(default=None),
) -> Caller:
    if not x_avcs_agent:
        return caller
    return agent_service.resolve_agent(ctx, caller, x_avcs_agent.strip())


def project_for(caller: Caller, project: str | None) -> str:
    resolved = project or caller.project_id
    if not resolved:
        raise Invalid("project is required (query parameter `project` or an agent session)")
    if caller.project_id and project and project != caller.project_id:
        raise Invalid("agent session belongs to a different project")
    return resolved
