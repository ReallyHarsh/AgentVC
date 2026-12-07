"""REST client shared by the `avcs` CLI and the `avcs-mcp` shim."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from cli.workspace import Workspace, load_cached_agent_id, save_cached_agent_id, session_cache_key


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: Any):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


class Unreachable(RuntimeError):
    pass


class AvcsClient:
    def __init__(self, server_url: str, token: str | None, project: str, tool: str = "custom",
                 label: str | None = None, timeout: float = 10.0, transport: httpx.BaseTransport | None = None,
                 session_root: Path | None = None):
        if not server_url:
            raise ValueError("server URL is not configured (AVCS_SERVER_URL or .avcs/config.yml)")
        self.server_url = server_url.rstrip("/")
        self.project = project
        self.tool = tool
        self.label = label
        self.token = token
        self.session_root = session_root
        self._session_key = session_cache_key(self.server_url, project, tool, label, token)
        self.agent_id: str | None = (load_cached_agent_id(session_root, self._session_key)
                                     if session_root else None)
        self._agent_from_cache = self.agent_id is not None
        headers = {"User-Agent": "avcs-client/0.1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._http = httpx.Client(base_url=server_url, headers=headers, timeout=timeout, transport=transport)

    @classmethod
    def from_workspace(cls, ws: Workspace, timeout: float = 10.0) -> "AvcsClient":
        return cls(ws.server_url, ws.token, ws.project, ws.tool, ws.label, timeout=timeout, session_root=ws.root)

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, agent: bool = False, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}))
        if agent:
            headers["X-Agent-Id"] = self.ensure_session()
        try:
            resp = self._http.request(method, path, headers=headers, **kwargs)
        except httpx.TransportError as exc:
            raise Unreachable(f"AgentVCS server unreachable: {exc}") from exc
        if resp.status_code == 404 and agent and self._agent_from_cache:
            # Cached session may belong to a recreated DB; drop cache and re-register once.
            self.agent_id = None
            self._agent_from_cache = False
            if self.session_root:
                save_cached_agent_id(self.session_root, self._session_key, None)
            headers["X-Agent-Id"] = self.ensure_session()
            try:
                resp = self._http.request(method, path, headers=headers, **kwargs)
            except httpx.TransportError as exc:
                raise Unreachable(f"AgentVCS server unreachable: {exc}") from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except ValueError:
                detail = resp.text
            raise ApiError(resp.status_code, detail)
        if resp.headers.get("content-type", "").startswith("application/json"):
            return resp.json()
        return resp.text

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

    # ---- operations (README section 9) ----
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
              lease_seconds: int | None = None) -> dict:
        body = {"paths": paths, "intent": intent, "task": task, "mode": mode, "branch": branch,
                "base_sha": base_sha}
        if lease_seconds:
            body["lease_seconds"] = lease_seconds
        return self._request("POST", "/claims", agent=True, json=body)

    def check(self, paths: list[str]) -> dict:
        return self._request("POST", "/claims/check", agent=True, json={"paths": paths})

    def release(self, claim_id: str, summary: str) -> dict:
        return self._request("POST", f"/claims/{claim_id}/release", agent=True, json={"summary": summary})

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
