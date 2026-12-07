"""GitHub webhook receiver. Unsigned or badly signed requests are rejected."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from server.api.deps import get_ctx
from server.services import webhook_service
from server.services.common import ServiceContext

router = APIRouter(tags=["enforcement"])

MAX_BODY = 5 * 1024 * 1024


@router.post("/webhooks/github")
async def github_webhook(request: Request, ctx: ServiceContext = Depends(get_ctx),
                         x_github_event: str | None = Header(default=None),
                         x_hub_signature_256: str | None = Header(default=None)):
    secret = ctx.settings.webhook_secret
    if not secret:
        raise HTTPException(503, "webhook secret is not configured (AVCS_WEBHOOK_SECRET)")
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "payload too large")
    if not webhook_service.signature_valid(secret, body, x_hub_signature_256):
        raise HTTPException(401, "invalid or missing X-Hub-Signature-256")
    try:
        payload = json.loads(body or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "body is not JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "body must be a JSON object")
    return await asyncio.to_thread(webhook_service.handle, ctx, x_github_event or "", payload)
