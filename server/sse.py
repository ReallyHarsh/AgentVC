"""Server-Sent Events built on the event log.

The stream polls the log by sequence number, so it works for events written by any
process (API workers, the analysis thread, admin commands) and resumes exactly from
`Last-Event-ID` after a reconnect.
"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

from fastapi import Request

from server.services import event_service
from server.services.common import ServiceContext

POLL_SECONDS = 0.5
KEEPALIVE_SECONDS = 15.0
BATCH = 200


def format_event(event: dict) -> str:
    data = json.dumps(event, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n"


async def event_stream(request: Request, ctx: ServiceContext, project_id: str,
                       since: int) -> AsyncIterator[str]:
    last = since
    idle = 0.0
    yield "retry: 2000\n\n"
    while True:
        if await request.is_disconnected():
            return

        def fetch(after: int = last):
            with ctx.storage.read() as uow:
                return event_service.events_since(uow, project_id, after, BATCH)

        events = await asyncio.to_thread(fetch)
        for event in events:
            last = event.seq
            yield format_event(event_service.event_dict(event))
        if events:
            idle = 0.0
            if len(events) == BATCH:
                continue
        else:
            idle += POLL_SECONDS
            if idle >= KEEPALIVE_SECONDS:
                idle = 0.0
                yield ": keepalive\n\n"
        await asyncio.sleep(POLL_SECONDS)
