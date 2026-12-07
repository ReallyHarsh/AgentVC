from fastapi.testclient import TestClient

from ..app import app
from ..models import STORE

client = TestClient(app)


def setup_module():
    STORE.users.clear()
    STORE.tasks.clear()
    STORE.add_user("asha", "t-asha")
    STORE.add_user("ben", "t-ben")


def test_me_requires_token():
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers={"Authorization": "Bearer t-asha"}).json()["name"] == "asha"


def test_tasks_are_per_user():
    created = client.post("/tasks", json={"title": "write demo"}, headers={"Authorization": "Bearer t-asha"})
    assert created.status_code == 200
    assert len(client.get("/tasks", headers={"Authorization": "Bearer t-asha"}).json()) == 1
    assert client.get("/tasks", headers={"Authorization": "Bearer t-ben"}).json() == []


def test_complete_task():
    task = client.post("/tasks", json={"title": "x"}, headers={"Authorization": "Bearer t-asha"}).json()
    done = client.post(f"/tasks/{task['id']}/done", headers={"Authorization": "Bearer t-asha"})
    assert done.json()["done"] is True
    assert client.post(f"/tasks/{task['id']}/done", headers={"Authorization": "Bearer t-ben"}).status_code == 404
