"""The sample FastAPI application used as the shared project in the demo."""

from __future__ import annotations

from fastapi import FastAPI

from . import tasks, user

app = FastAPI(title="Sample task manager")
app.include_router(user.router)
app.include_router(tasks.router)
