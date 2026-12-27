"""Response shapes for rider offers. `offer_id` and `order_id` are fixed by the brief."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.dispatch.models import Offer, OfferStatus


class OfferOut(BaseModel):
    offer_id: uuid.UUID
    order_id: uuid.UUID
    status: OfferStatus
    expires_at: datetime = Field(description="Accept before this time")
    distance_meters: float = Field(description="Rider's distance to the restaurant when offered")
    batch_with_order_id: uuid.UUID | None = Field(
        description="Batched offer: the order you already have; pick both up on one trip"
    )
    surge: bool = Field(
        description="The area is busy and nobody nearer was free, so it's offered further out"
    )


class OffersList(BaseModel):
    offers: list[OfferOut]


def offer_out(offer: Offer) -> OfferOut:
    return OfferOut(
        offer_id=offer.id,
        order_id=offer.order_id,
        status=offer.status,
        expires_at=offer.expires_at,
        distance_meters=round(offer.distance_meters, 1),
        batch_with_order_id=offer.batch_with_order_id,
        surge=offer.surge,
    )
