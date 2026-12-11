"""Event replay and the live SSE stream."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from server.api.deps import current_human, get_ctx
from server.services import event_service, project_service
from server.services.common import Caller, ServiceContext
from server.sse import event_stream

router = APIRouter(tags=["events"])


@router.get("/events")
def list_events(project: str = Query(min_length=1, max_length=64), since: int = Query(default=0, ge=0),
                limit: int = Query(default=500, ge=1, le=5000), _: Caller = Depends(current_human),
                ctx: ServiceContext = Depends(get_ctx)):
    with ctx.storage.read() as uow:
        project_service.get_project(uow, project)
        events = event_service.events_since(uow, project, since, limit)
    return [event_service.event_dict(e) for e in events]


@router.get("/stream")
def stream(request: Request, project: str = Query(min_length=1, max_length=64),
           since: int | None = Query(default=None, ge=0),
           last_event_id: str | None = Header(default=None),
           caller: Caller = Depends(current_human), ctx: ServiceContext = Depends(get_ctx)):
    """SSE of new events. Reconnecting clients resume from `Last-Event-ID`.

    The stream ends (after an `access.revoked` event) once the caller's access is revoked."""
    with ctx.storage.read() as uow:
        project_service.get_project(uow, project)
    start = since
    if last_event_id and last_event_id.strip().isdigit():
        start = int(last_event_id.strip())
    if start is None:
        with ctx.storage.read() as uow:
            recent = uow.events.recent(project, 1)
        start = recent[-1].seq if recent else 0

    def still_allowed() -> bool:
        with ctx.storage.read() as uow:
            human = uow.humans.get(caller.human_id)
        return human is not None and not human.revoked_at

    return StreamingResponse(
        event_stream(request, ctx, project, start, still_allowed),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
