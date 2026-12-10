"""Dashboard pages. Auth uses an HttpOnly, SameSite=Strict cookie holding the human's token."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from server.api.deps import COOKIE_NAME, get_ctx
from server.resources import resource_dir
from server.services import auth_service, project_service
from server.services.common import ServiceContext, ServiceError

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(resource_dir("web") / "templates"))


class LoginBody(BaseModel):
    token: str = Field(min_length=8, max_length=256)


def _caller_or_none(request: Request, ctx: ServiceContext):
    token = request.cookies.get(COOKIE_NAME)
    try:
        if token:
            return auth_service.authenticate(ctx, token)
    except ServiceError:
        if not ctx.settings.dev_no_auth:
            return None
    if ctx.settings.dev_no_auth:
        return auth_service.default_admin_caller(ctx)
    return None


@router.get("/")
def dashboard(request: Request, project: str | None = None, ctx: ServiceContext = Depends(get_ctx)):
    caller = _caller_or_none(request, ctx)
    if caller is None:
        return RedirectResponse("/login", status_code=303)
    with ctx.storage.read() as uow:
        projects = [p.id for p in uow.projects.list()]
        selected = project if project in projects else (projects[0] if projects else None)
        protected = [p.pattern for p in uow.policies.list(selected)] if selected else []
        policy = {}
        if selected:
            proj_obj = project_service.get_project(uow, selected)
            policy = {
                "require_claim": project_service.require_claim(proj_obj),
                "protected": protected,
                "max_exclusive_paths": project_service.max_exclusive_files(proj_obj),
                "disallow_top_level_dir_exclusive": project_service.disallow_top_level_dir_exclusive(proj_obj),
            }
    return templates.TemplateResponse(request, "dashboard.html", {
        "projects": projects, "project": selected, "human": caller.human_name, "is_admin": caller.is_admin,
        "protected": protected, "policy": policy,
    })


@router.get("/login")
def login_page(request: Request, ctx: ServiceContext = Depends(get_ctx)):
    if ctx.settings.dev_no_auth:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {})


@router.post("/login")
def login(body: LoginBody, request: Request, ctx: ServiceContext = Depends(get_ctx)):
    caller = auth_service.authenticate(ctx, body.token)
    response = JSONResponse({"ok": True, "human": caller.human_name})
    response.set_cookie(COOKIE_NAME, body.token.strip(), httponly=True, samesite="strict",
                        secure=ctx.settings.cookie_secure, max_age=7 * 24 * 3600)
    return response


@router.post("/logout")
def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE_NAME)
    return response
