"""Data models for the sample task-manager API (in-memory storage)."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count


@dataclass
class User:
    id: int
    name: str
    token: str


@dataclass
class Task:
    id: int
    owner_id: int
    title: str
    done: bool = False


@dataclass
class Store:
    users: dict[str, User] = field(default_factory=dict)   # token -> user
    tasks: dict[int, Task] = field(default_factory=dict)
    _ids: count = field(default_factory=lambda: count(1))

    def add_user(self, name: str, token: str) -> User:
        user = User(next(self._ids), name, token)
        self.users[token] = user
        return user

    def add_task(self, owner: User, title: str) -> Task:
        task = Task(next(self._ids), owner.id, title)
        self.tasks[task.id] = task
        return task


STORE = Store()
