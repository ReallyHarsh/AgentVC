"""User routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from . import auth

router = APIRouter()


@router.get("/me")
def me(token: str = Depends(auth.bearer_token)) -> dict:
    user = auth.get_current_user(token)
    return {"id": user.id, "name": user.name}
