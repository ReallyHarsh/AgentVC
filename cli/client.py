"""REST client shared by the `avcs` CLI and the `avcs-mcp` shim."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from cli.workspace import Workspace, load_cached_agent_id, save_cached_agent_id, session_cache_key


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: Any):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def format_api_error(exc: ApiError, server_url: str = "") -> str:
    """Turn HTTP API errors into clear, actionable guidance for CLI and MCP users."""
    detail = exc.detail.get("detail", exc.detail) if isinstance(exc.detail, dict) else exc.detail
    if exc.status == 401:
        target = f" --server {server_url}" if server_url else ""
        return f"Server refused (401): {detail}. Run `avcs login{target}` or check AVCS_TOKEN."
    if exc.status == 403:
        return f"Server refused (403): {detail}. Check that your user has permission for this action."
    return f"Server refused ({exc.status}): {detail}"


class Unreachable(RuntimeError):
    pass


def pair_with_passkey(
    server_url: str,
    passkey: str,
    tool: str | None = None,
    label: str | None = None,
    timeout: float = 15.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Redeem a single-use dashboard passkey via POST /agents/pair (no prior token required)."""
    normalized = (server_url or "").strip().rstrip("/")
    if not normalized:
        raise ValueError("server URL is required (AVCS_SERVER_URL, .avcs/config.yml, or server_url argument)")
    body: dict[str, Any] = {"passkey": passkey.strip()}
    if tool and tool.strip():
        body["tool"] = tool.strip()
    if label and label.strip():
        body["label"] = label.strip()
    try:
        with httpx.Client(base_url=normalized, timeout=httpx.Timeout(timeout, connect=5.0),
                          headers={"User-Agent": "avcs-client/0.1"}, transport=transport) as http:
            resp = http.post("/agents/pair", json=body)
    except httpx.TimeoutException as exc:
        raise Unreachable(f"AgentVCS server timed out at {normalized} ({exc}).") from exc
    except httpx.TransportError as exc:
        raise Unreachable(f"AgentVCS server unreachable at {normalized} ({exc}).") from exc
    if resp.status_code >= 400:
        try:
            detail = resp.json()
        except ValueError:
            detail = resp.text
        raise ApiError(resp.status_code, detail)
    return resp.json()


class AvcsClient:
    def __init__(self, server_url: str, token: str | None, project: str, tool: str = "custom",
                 label: str | None = None, timeout: float = 20.0, connect_timeout: float = 5.0,
                 transport: httpx.BaseTransport | None = None, session_root: Path | None = None):
        normalized = (server_url or "").strip().rstrip("/")
        if not normalized:
            raise ValueError("server URL is not configured (AVCS_SERVER_URL or .avcs/config.yml)")
        self.server_url = normalized
        self.project = project
        self.tool = tool
        self.label = label
        self.token = token
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self.session_root = session_root
        self._session_key = session_cache_key(self.server_url, project, tool, label, token)
        self.agent_id: str | None = (load_cached_agent_id(session_root, self._session_key)
                                     if session_root else None)
        self._agent_from_cache = self.agent_id is not None
        self._base_headers = {"User-Agent": "avcs-client/0.1"}
        if token:
            self._base_headers["Authorization"] = f"Bearer {token}"
        http_timeout = httpx.Timeout(timeout, connect=min(connect_timeout, timeout),
                                     write=timeout, pool=min(connect_timeout, timeout))
        self._http = httpx.Client(
            base_url=self.server_url, headers=self._base_headers, timeout=http_timeout, transport=transport,
        )

    @classmethod
    def from_workspace(cls, ws: Workspace, timeout: float = 20.0) -> "AvcsClient":
        return cls(ws.server_url, ws.token, ws.project, ws.tool, ws.label, timeout=timeout, session_root=ws.root)

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def _send_once(self, method: str, path: str, headers: dict[str, str], **kwargs: Any) -> tuple[int, str, str]:
        try:
            resp = self._http.request(method, path, headers=headers, **kwargs)
        except httpx.TimeoutException as exc:
            raise Unreachable(
                f"AgentVCS server timed out at {self.server_url} ({exc}). "
                "Check network connectivity or server load."
            ) from exc
        except httpx.TransportError as exc:
            raise Unreachable(
                f"AgentVCS server unreachable at {self.server_url} ({exc}). "
                "Check the server URL, network connection, and that the server is running."
            ) from exc
        return resp.status_code, resp.headers.get("content-type", ""), resp.text

    def _request(self, method: str, path: str, agent: bool = False, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}))
        if agent:
            headers["X-Agent-Id"] = self.ensure_session()
        status, ctype, text = self._send_once(method, path, headers, **kwargs)
        if status == 404 and agent and (self._agent_from_cache or "register a session first" in text):
            # Session may belong to a recreated DB (cached on disk or held in memory by MCP);
            # drop it and re-register once.
            self.agent_id = None
            self._agent_from_cache = False
            if self.session_root:
                save_cached_agent_id(self.session_root, self._session_key, None)
            headers["X-Agent-Id"] = self.ensure_session()
            status, ctype, text = self._send_once(method, path, headers, **kwargs)
        if status >= 400:
            try:
                detail = json.loads(text)
            except ValueError:
                detail = text
            raise ApiError(status, detail)
        if ctype.startswith("application/json"):
            return json.loads(text)
        return text

    def ensure_session(self) -> str:
        if self.agent_id is None:
            if not self.project:
                raise ValueError("project is not configured (AVCS_PROJECT or .avcs/config.yml)")
            data = self._request("POST", "/agents/session",
                                 json={"project": self.project, "tool": self.tool, "label": self.label})
            self.agent_id = data["agent_id"]
            self._agent_from_cache = False
            if self.session_root and self.agent_id:
                save_cached_agent_id(self.session_root, self._session_key, self.agent_id)
        return self.agent_id

    # ---- operations ----
    def health(self) -> dict:
        return self._request("GET", "/healthz")

    def projects(self) -> list:
        return self._request("GET", "/projects")

    def put_policies(self, config: dict[str, Any]) -> dict:
        return self._request("PUT", f"/projects/{self.project}/policies", json=config)

    def ledger(self) -> dict:
        return self._request("GET", "/ledger", params={"project": self.project})

    def claim(self, paths: list[str], intent: str, task: str = "", mode: str = "exclusive",
              branch: str | None = None, base_sha: str | None = None,
              lease_seconds: int | None = None, context: dict[str, Any] | None = None) -> dict:
        body: dict[str, Any] = {"paths": paths, "intent": intent, "task": task, "mode": mode,
                                "branch": branch, "base_sha": base_sha}
        if lease_seconds:
            body["lease_seconds"] = lease_seconds
        if context:
            body["context"] = context
        return self._request("POST", "/claims", agent=True, json=body)

    def check(self, paths: list[str]) -> dict:
        return self._request("POST", "/claims/check", agent=True, json={"paths": paths})

    def release(self, claim_id: str, summary: str, context: dict[str, Any] | None = None) -> dict:
        body: dict[str, Any] = {"summary": summary}
        if context:
            body["context"] = context
        return self._request("POST", f"/claims/{claim_id}/release", agent=True, json=body)

    def update_context(self, claim_id: str, working_summary: str = "", symbols: list[str] | None = None,
                       assumptions: str = "", progress: str | None = None) -> dict:
        body: dict[str, Any] = {"working_summary": working_summary, "symbols": symbols or [],
                                "assumptions": assumptions}
        if progress is not None:
            body["progress"] = progress
        return self._request("POST", f"/claims/{claim_id}/context", agent=True, json=body)

    def heartbeat(self, claim_id: str) -> dict:
        return self._request("POST", f"/claims/{claim_id}/heartbeat", agent=True)

    def declare(self, target: str, kind: str, before: str, after: str, claim_id: str | None = None,
                branch: str | None = None, new_symbol: str | None = None) -> dict:
        body: dict[str, Any] = {
            "old_symbol": target, "kind": kind, "before": before, "after": after,
            "claim_id": claim_id, "branch": branch,
        }
        if new_symbol:
            body["new_symbol"] = new_symbol
        return self._request("POST", "/contracts", agent=True, json=body)

    def inbox(self, mark_read: bool = True) -> list:
        return self._request("GET", "/inbox", agent=True, params={"mark_read": str(mark_read).lower()})

    def decide(self, text: str) -> dict:
        return self._request("POST", "/decisions", agent=True, json={"text": text})

    def brief(self, task: str, paths: list[str]) -> str:
        return self._request("POST", "/brief", agent=True, json={"task": task, "paths": paths})

    def verify(self, branch: str | None, changed_files: list[str], ci: bool, use_agent: bool = False) -> dict:
        return self._request("POST", "/verify", agent=use_agent, json={
            "project": self.project, "branch": branch, "changed_files": changed_files, "ci": ci,
        })
    def publish_context(self, key: str, value: Any, ttl_seconds: int | None = None) -> dict:
        body: dict[str, Any] = {"key": key, "value": value, "project": self.project}
        if ttl_seconds is not None:
            body["ttl_seconds"] = ttl_seconds
        return self._request("POST", "/context", agent=True, json=body)

    def get_context(self, key: str) -> dict:
        return self._request("GET", f"/context/{key}", agent=True, params={"project": self.project})