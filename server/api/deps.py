"""Shared FastAPI dependencies: service context and authentication."""

from __future__ import annotations

from fastapi import Depends, Header, Request

from server.services import agent_service, auth_service
from server.services.common import Caller, Forbidden, Invalid, ServiceContext, ServiceError

COOKIE_NAME = "avcs_token"
AGENT_HEADER = "X-Agent-Id"
AGENT_HEADER_ALIAS = "X-AVCS-Agent"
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
            if not ctx.settings.dev_no_auth:
                raise Forbidden(f"cookie-authenticated requests must send the {CSRF_HEADER}: 1 header")
            token = None
    if token is not None:
        try:
            return auth_service.authenticate(ctx, token)
        except ServiceError:
            if not ctx.settings.dev_no_auth:
                raise
    if ctx.settings.dev_no_auth:
        return auth_service.default_admin_caller(ctx)
    return auth_service.authenticate(ctx, token)


def _agent_header(x_agent_id: str | None, x_avcs_agent: str | None) -> str | None:
    raw = x_agent_id or x_avcs_agent
    return raw.strip() if raw and raw.strip() else None


def current_agent(
    caller: Caller = Depends(current_human),
    ctx: ServiceContext = Depends(get_ctx),
    x_agent_id: str | None = Header(default=None),
    x_avcs_agent: str | None = Header(default=None),
) -> Caller:
    """An agent-scoped call. Resolving the agent is also the lease heartbeat."""
    agent_id = _agent_header(x_agent_id, x_avcs_agent)
    if not agent_id:
        raise Invalid(f"this endpoint needs the {AGENT_HEADER} header from POST /agents/session")
    return agent_service.resolve_agent(ctx, caller, agent_id)


def optional_agent(
    caller: Caller = Depends(current_human),
    ctx: ServiceContext = Depends(get_ctx),
    x_agent_id: str | None = Header(default=None),
    x_avcs_agent: str | None = Header(default=None),
) -> Caller:
    agent_id = _agent_header(x_agent_id, x_avcs_agent)
    if not agent_id:
        return caller
    return agent_service.resolve_agent(ctx, caller, agent_id)


def project_for(caller: Caller, project: str | None) -> str:
    resolved = project or caller.project_id
    if not resolved:
        raise Invalid("project is required (query parameter `project` or an agent session)")
    if caller.project_id and project and project != caller.project_id:
        raise Invalid("agent session belongs to a different project")
    return resolved
