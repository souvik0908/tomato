"""
Live tracking endpoint: GET /api/orders/{id}/track (Server-Sent Events).

Routes only handle HTTP. All logic lives in app.tracking.service.
"""

import uuid

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.auth.dependencies import StreamUser
from app.errors import AUTH_ERRORS, VALIDATION_ERROR, error_docs
from app.tracking import service

router = APIRouter(prefix="/api/orders", tags=["tracking"])

EXAMPLE_STREAM = (
    "event: snapshot\n"
    'data: {"order_id": "...", "status": "READY", "rider_id": "...", '
    '"rider_location": {"lat": 22.57, "lng": 88.36, "at": "2026-12-26T19:00:00+00:00"}, '
    '"eta_seconds": 840}\n\n'
    "event: location\n"
    'data: {"order_id": "...", "rider_id": "...", "lat": 22.571, "lng": 88.362, '
    '"at": "2026-12-26T19:00:05+00:00", "eta_seconds": 815}\n\n'
    ": heartbeat\n\n"
    "event: status\n"
    'data: {"order_id": "...", "status": "PICKED_UP", "rider_id": "...", "eta_seconds": 420}\n\n'
)


@router.get(
    "/{order_id}/track",
    response_class=StreamingResponse,
    summary="Track an order live (SSE)",
    description=(
        "A Server-Sent Events stream (`text/event-stream`). Open to the order's customer, its "
        "restaurant, its assigned rider, or an admin; anyone else gets `404`.\n\n"
        "**Auth:** `Authorization: Bearer <token>`, or `?token=<token>` for browsers "
        "(`EventSource` can't send headers).\n\n"
        "**Events** (each `data` is JSON):\n"
        "- `snapshot`: sent first. `order_id`, `status`, `rider_id`, `rider_location` "
        "(`{lat, lng, at}` or null), `eta_seconds`\n"
        "- `status`: the status or rider changed. `order_id`, `status`, `rider_id`, "
        "`eta_seconds`\n"
        "- `location`: the rider moved (about every 5 s). `order_id`, `rider_id`, `lat`, "
        "`lng`, `at`, `eta_seconds`\n"
        "- `: heartbeat` comment lines when nothing else was sent for a while\n\n"
        "**ETA** (`eta_seconds`, until delivery): before pickup, rider to restaurant to "
        "customer; after pickup, rider to customer. `null` until a rider is assigned, while "
        "their position is unknown, and once the order is finished.\n\n"
        "**End:** after `DELIVERED` or `CANCELLED` the final `status` event is sent and the "
        "stream closes. Tracking a finished order returns just the snapshot."
    ),
    responses={
        200: {
            "description": "The event stream",
            "content": {"text/event-stream": {"example": EXAMPLE_STREAM}},
        },
        **error_docs(
            *AUTH_ERRORS,
            (404, "ORDER_NOT_FOUND", "No such order, or it isn't yours"),
            VALIDATION_ERROR,
        ),
    },
)
async def track_order(order_id: uuid.UUID, user: StreamUser):
    events = await service.start_tracking(user, order_id)
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        # no-cache: never serve a stored copy. X-Accel-Buffering: tell proxies
        # to pass events through immediately instead of collecting them.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
