"""Tests for multi-computer internet deployment hardening (SSE headers, SQLite PRAGMAs, client resilience)."""

from __future__ import annotations

import httpx
import pytest

from cli.client import ApiError, AvcsClient, Unreachable, format_api_error
from server.config import Settings
from server.storage.sqlite_repo import SqliteStorage


def test_sqlite_connect_pragmas(tmp_path):
    storage = SqliteStorage(tmp_path / "pragmas.db")
    storage.migrate()
    conn = storage._connect()
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        synchronous = conn.execute("PRAGMA synchronous").fetchone()[0]
    finally:
        conn.close()
    assert str(journal_mode).lower() == "wal"
    assert int(busy_timeout) >= 5000
    assert int(foreign_keys) == 1
    assert int(synchronous) == 1  # NORMAL


def test_sse_stream_proxy_headers(world, live):
    headers = {"Authorization": f"Bearer {world.tokens['asha']}"} if "asha" in world.tokens else {}
    if not headers:
        world.human("asha")
        headers = {"Authorization": f"Bearer {world.tokens['asha']}"}
    with httpx.Client(timeout=5.0) as client:
        with client.stream("GET", f"{live.url}/stream?project={world.project}", headers=headers) as resp:
            assert resp.status_code == 200
            assert resp.headers.get("cache-control") == "no-cache"
            assert resp.headers.get("x-accel-buffering") == "no"


def test_avcs_client_normalizes_server_url_and_handles_errors():
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/ledger":
            return httpx.Response(401, json={"detail": "invalid token"})
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(403, json={"detail": "admin required"})

    client = AvcsClient(
        "https://agentvcs-demo.fly.dev/// ",
        token="avcs_test",
        project="demo",
        transport=httpx.MockTransport(handler),
    )
    try:
        assert client.server_url == "https://agentvcs-demo.fly.dev"
        assert client.health() == {"ok": True}
        assert seen_urls[0] == "https://agentvcs-demo.fly.dev/healthz"

        with pytest.raises(ApiError) as err_401:
            client.ledger()
        msg_401 = format_api_error(err_401.value, client.server_url)
        assert "401" in msg_401 and "avcs login --server https://agentvcs-demo.fly.dev" in msg_401

        with pytest.raises(Unreachable) as err_timeout:
            client._request("GET", "/timeout")
        assert "https://agentvcs-demo.fly.dev" in str(err_timeout.value)
    finally:
        client.close()


def test_settings_proxy_and_cookie_env(monkeypatch):
    monkeypatch.setenv("AVCS_COOKIE_SECURE", "true")
    monkeypatch.setenv("AVCS_FORWARDED_ALLOW_IPS", "10.0.0.0/8")
    monkeypatch.setenv("AVCS_DEV_NO_AUTH", "false")
    s = Settings.from_env()
    assert s.cookie_secure is True
    assert s.forwarded_allow_ips == "10.0.0.0/8"
    assert s.dev_no_auth is False
