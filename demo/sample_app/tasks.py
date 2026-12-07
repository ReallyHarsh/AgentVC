"""Task routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .auth import bearer_token, get_current_user
from .models import STORE

router = APIRouter()


class NewTask(BaseModel):
    title: str


@router.get("/tasks")
def list_tasks(token: str = Depends(bearer_token)) -> list[dict]:
    user = get_current_user(token)
    return [vars(t) for t in STORE.tasks.values() if t.owner_id == user.id]


@router.post("/tasks")
def create_task(body: NewTask, token: str = Depends(bearer_token)) -> dict:
    user = get_current_user(token)
    return vars(STORE.add_task(user, body.title))


@router.post("/tasks/{task_id}/done")
def complete_task(task_id: int, token: str = Depends(bearer_token)) -> dict:
    user = get_current_user(token)
    task = STORE.tasks.get(task_id)
    if task is None or task.owner_id != user.id:
        raise HTTPException(status_code=404, detail="task not found")
    task.done = True
    return vars(task)
