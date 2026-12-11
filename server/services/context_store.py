"""Fast shared context store backed by Redis (with in-memory fallback for local/tests)."""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

import redis

log = logging.getLogger("avcs.context")


class ContextStore:
    def __init__(self, redis_url: str = "") -> None:
        self._lock = threading.Lock()
        self._memory: dict[str, str] = {}
        self._client: redis.Redis | None = None
        if redis_url.strip():
            self._client = redis.from_url(
                redis_url.strip(),
                decode_responses=True,
                socket_connect_timeout=3,
                socket_timeout=3,
            )
            log.info("ContextStore initialized with Redis backend")
        else:
            log.info("ContextStore initialized with in-memory fallback (AVCS_REDIS_URL not set)")

    @staticmethod
    def _redis_key(project_id: str, key: str) -> str:
        return f"avcs:ctx:{project_id}:{key}"

    def set(
        self,
        project_id: str,
        key: str,
        value: Any,
        *,
        updated_by: str,
        agent_id: str | None,
        updated_at: str,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        payload = {
            "project_id": project_id,
            "key": key,
            "value": value,
            "updated_by": updated_by,
            "agent_id": agent_id,
            "updated_at": updated_at,
        }
        raw = json.dumps(payload, separators=(",", ":"))
        full_key = self._redis_key(project_id, key)
        if self._client is not None:
            if ttl_seconds:
                self._client.setex(full_key, ttl_seconds, raw)
            else:
                self._client.set(full_key, raw)
        else:
            with self._lock:
                self._memory[full_key] = raw
        return payload

    def get(self, project_id: str, key: str) -> dict[str, Any] | None:
        full_key = self._redis_key(project_id, key)
        if self._client is not None:
            raw = self._client.get(full_key)
        else:
            with self._lock:
                raw = self._memory.get(full_key)
        if raw is None:
            return None
        return json.loads(raw)

    def clear(self) -> int:
        """Delete all avcs:ctx:* entries from Redis or in-memory store."""
        if self._client is not None:
            keys = list(self._client.scan_iter(match="avcs:ctx:*"))
            if keys:
                self._client.delete(*keys)
            return len(keys)
        with self._lock:
            count = len(self._memory)
            self._memory.clear()
            return count