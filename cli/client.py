"""REST client shared by the `avcs` CLI and the `avcs-mcp` shim."""

from __future__ import annotations

from typing import Any

import httpx

from cli.workspace import Workspace


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: Any):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


class Unreachable(RuntimeError):
    pass


class AvcsClient:
    def __init__(self, server_url: str, token: str | None, project: str, tool: str = "custom",
                 label: str | None = None, timeout: float = 10.0, transport: httpx.BaseTransport | None = None):
        if not server_url:
            raise ValueError("server URL is not configured (AVCS_SERVER_URL or .avcs/config.yml)")
        self.project = project
        self.tool = tool
        self.label = label
        self.agent_id: str | None = None
        headers = {"User-Agent": "avcs-client/0.1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._http = httpx.Client(base_url=server_url, headers=headers, timeout=timeout, transport=transport)

    @classmethod
    def from_workspace(cls, ws: Workspace, timeout: float = 10.0) -> "AvcsClient":
        return cls(ws.server_url, ws.token, ws.project, ws.tool, ws.label, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, agent: bool = False, **kwargs: Any) -> Any:
        headers = kwargs.pop("headers", {})
        if agent:
            headers["X-AVCS-Agent"] = self.ensure_session()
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
        return self.agent_id

    # ---- operations (README section 9) ----
    def health(self) -> dict:
        return self._request("GET", "/healthz")

    def projects(self) -> list:
        return self._request("GET", "/projects")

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
                branch: str | None = None) -> dict:
        return self._request("POST", "/contracts", agent=True, json={
            "target": target, "kind": kind, "before": before, "after": after, "claim_id": claim_id,
            "branch": branch})

    def inbox(self, mark_read: bool = True) -> list:
        return self._request("GET", "/inbox", agent=True, params={"mark_read": str(mark_read).lower()})

    def decide(self, text: str) -> dict:
        return self._request("POST", "/decisions", agent=True, json={"text": text})

    def brief(self, task: str, paths: list[str]) -> str:
        return self._request("POST", "/brief", agent=True, json={"task": task, "paths": paths})

    def verify(self, branch: str | None, changed_files: list[str], ci: bool) -> dict:
        return self._request("POST", "/verify", json={"project": self.project, "branch": branch,
                                                      "changed_files": changed_files, "ci": ci})
