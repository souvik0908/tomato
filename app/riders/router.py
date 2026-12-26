"""
Rider endpoints: location pings.

Routes only handle HTTP. All logic lives in app.riders.service.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.dependencies import require_roles
from app.auth.models import Role
from app.auth.security import TokenUser
from app.errors import AUTH_ERRORS, VALIDATION_ERROR, AppError, error_docs
from app.riders import service
from app.riders.schemas import LocationPing, RiderLocationOut

router = APIRouter(prefix="/api/riders", tags=["riders"])

RiderUser = Annotated[TokenUser, Depends(require_roles(Role.RIDER))]


@router.post(
    "/{rider_id}/location",
    response_model=RiderLocationOut,
    summary="Send the rider's current location",
    description=(
        "Rider only, and only for themself (`rider_id` must be the caller's id). "
        "Riders send this every 5 seconds while working.\n\n"
        "Each ping marks the rider **online**. A rider with no ping for "
        "`RIDER_OFFLINE_SECONDS` (60 by default) is offline and isn't offered orders. "
        "Only the latest position is kept.\n\n"
        "Body: `{lat, lng}`. Extra fields (heading, speed, ...) are accepted and ignored. "
        "Latitude is limited to ±85.05° (a Redis GEO limit)."
    ),
    responses=error_docs(
        *AUTH_ERRORS,
        (403, "FORBIDDEN", "Not a rider, or rider_id isn't your own id"),
        VALIDATION_ERROR,
    ),
)
async def send_location(rider_id: uuid.UUID, ping: LocationPing, user: RiderUser):
    if user.id != rider_id:
        raise AppError(403, "FORBIDDEN", "You can only send your own location")
    position = await service.record_ping(rider_id, ping.lat, ping.lng)
    return RiderLocationOut(
        rider_id=position.rider_id,
        lat=position.lat,
        lng=position.lng,
        online=True,
        last_seen=position.last_seen,
    )
