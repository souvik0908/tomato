"""
Rider offer endpoints: list, accept, reject.

Routes only handle HTTP. All logic lives in app.dispatch.service.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth.dependencies import CurrentUser, require_roles
from app.auth.models import Role
from app.auth.security import TokenUser
from app.db import SessionDep
from app.dispatch import service
from app.dispatch.schemas import OfferOut, OffersList, offer_out
from app.errors import AUTH_ERRORS, VALIDATION_ERROR, AppError, error_docs

router = APIRouter(prefix="/api/riders", tags=["dispatch"])

RiderUser = Annotated[TokenUser, Depends(require_roles(Role.RIDER))]

NOT_YOURS = (403, "FORBIDDEN", "rider_id isn't your own id")
OFFER_NOT_FOUND = (404, "OFFER_NOT_FOUND", "No such offer for this rider")
OFFER_EXPIRED = (409, "OFFER_EXPIRED", "The offer's time ran out")
OFFER_NOT_PENDING = (409, "OFFER_NOT_PENDING", "Already accepted, rejected or cancelled")


def _must_be_self(user: TokenUser, rider_id: uuid.UUID) -> None:
    if user.id != rider_id:
        raise AppError(403, "FORBIDDEN", "You can only act on your own offers")


@router.get(
    "/{rider_id}/offers",
    response_model=OffersList,
    summary="List a rider's open offers",
    description=(
        "The rider (for themself) or an admin. Returns offers still waiting for an answer: "
        "pending and not yet expired. Each must be accepted before `expires_at` "
        "(`OFFER_TIMEOUT_SECONDS` after it was made, 30 s by default)."
    ),
    responses=error_docs(*AUTH_ERRORS, (403, "FORBIDDEN", "Not this rider or an admin")),
)
async def list_offers(rider_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    if user.role != Role.ADMIN:
        _must_be_self(user, rider_id)
    offers = await service.list_pending_offers(session, rider_id)
    return OffersList(offers=[offer_out(o) for o in offers])


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    response_model=OfferOut,
    summary="Accept an offer",
    description=(
        "The rider only. Assigns the order to the rider, atomically: the offer must still be "
        "pending and not expired, the rider must be below capacity, and the order must still "
        "need a rider. Otherwise nothing changes and a `409` explains why. After accepting, "
        "the order shows this `rider_id` and the rider can mark it `PICKED_UP`."
    ),
    responses=error_docs(
        *AUTH_ERRORS,
        NOT_YOURS,
        OFFER_NOT_FOUND,
        OFFER_EXPIRED,
        OFFER_NOT_PENDING,
        (409, "RIDER_AT_CAPACITY", "Already carrying as many orders as allowed"),
        (409, "ORDER_UNAVAILABLE", "The order no longer needs a rider"),
        VALIDATION_ERROR,
    ),
)
async def accept(rider_id: uuid.UUID, offer_id: uuid.UUID, user: RiderUser, session: SessionDep):
    _must_be_self(user, rider_id)
    return offer_out(await service.accept_offer(session, rider_id, offer_id))


@router.post(
    "/{rider_id}/offers/{offer_id}/reject",
    response_model=OfferOut,
    summary="Reject an offer",
    description=(
        "The rider only. The order is offered to the next rider straight away instead of "
        "after the timeout. The rider isn't offered this order again until every other "
        "free rider in range has been tried."
    ),
    responses=error_docs(
        *AUTH_ERRORS, NOT_YOURS, OFFER_NOT_FOUND, OFFER_EXPIRED, OFFER_NOT_PENDING, VALIDATION_ERROR
    ),
)
async def reject(rider_id: uuid.UUID, offer_id: uuid.UUID, user: RiderUser, session: SessionDep):
    _must_be_self(user, rider_id)
    return offer_out(await service.reject_offer(session, rider_id, offer_id))
