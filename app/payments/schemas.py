"""Request/response shapes for the payment webhook (format fixed by the brief)."""

import uuid
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.payments.models import PaymentResult

PAYMENT_SUCCEEDED = "payment.succeeded"


class WebhookEvent(BaseModel):
    """The envelope every event has. `data` depends on the event type."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "evt_123",
                    "type": PAYMENT_SUCCEEDED,
                    "data": {"order_id": "3f2b8c1e-0000-4000-8000-000000000000", "amount": 560.0},
                }
            ]
        }
    )

    id: str = Field(min_length=1, max_length=255, description="Provider's event id")
    type: str = Field(min_length=1, max_length=100, examples=[PAYMENT_SUCCEEDED])
    data: dict[str, Any] = Field(
        default_factory=dict, description="For payment.succeeded: {order_id, amount}"
    )


class PaymentSucceededData(BaseModel):
    """`data` of a payment.succeeded event."""

    order_id: uuid.UUID
    amount: Decimal = Field(ge=0, description="Must equal the order's total")


class WebhookResult(BaseModel):
    received: bool = True
    duplicate: bool = Field(description="True if this event id was already processed")
    result: PaymentResult
