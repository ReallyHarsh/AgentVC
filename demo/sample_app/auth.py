"""Authentication helpers."""

from __future__ import annotations

from fastapi import Header, HTTPException

from .models import STORE, User


def get_current_user(token: str) -> User:
    """Return the user for a bearer token or raise 401."""
    user = STORE.users.get(token)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid token")
    return user


def bearer_token(authorization: str = Header(default="")) -> str:
    return authorization.removeprefix("Bearer ").strip()
