"""Request and response shapes for AI support and the admin delays list."""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.config import settings
from app.orders.state_machine import OrderStatus
from app.support.delays import Delay, DelayReason

# ---------- Ask ----------


class ChatMessage(BaseModel):
    """An earlier message in the conversation, sent back by the client."""

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class AskRequest(BaseModel):
    order_id: uuid.UUID
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    history: list[ChatMessage] = Field(
        default_factory=list,
        description="Earlier messages of this conversation, oldest first "
        "(at most SUPPORT_MAX_HISTORY, 10 by default). Facts in them are never trusted; "
        "the assistant always looks the order up again.",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "order_id": "6f1c2d1e-8a4b-4c1f-9a77-1d2e3f4a5b6c",
                "question": "Why is it taking so long?",
                "history": [
                    {"role": "user", "content": "Where is my order?"},
                    {"role": "assistant", "content": "The restaurant is preparing it."},
                ],
            }
        }
    }

    @field_validator("history")
    @classmethod
    def not_too_long(cls, history: list[ChatMessage]) -> list[ChatMessage]:
        if len(history) > settings.support_max_history:
            raise ValueError(f"at most {settings.support_max_history} earlier messages")
        return history


class DelayOut(BaseModel):
    late: bool
    reason: DelayReason | None = Field(description="null for finished orders")
    stage: str | None
    minutes_in_stage: float | None
    limit_minutes: float | None


def delay_out(delay: Delay) -> DelayOut:
    return DelayOut(
        late=delay.late,
        reason=delay.reason,
        stage=delay.stage,
        minutes_in_stage=delay.minutes_in_stage,
        limit_minutes=delay.limit_minutes,
    )


class AskResponse(BaseModel):
    answer: str
    answered_by: Literal["llm", "fallback"] = Field(
        description="`llm`, or `fallback` for a templated answer (no LLM key, LLM error, "
        "or the LLM's answer failed the fact check)"
    )
    order_id: uuid.UUID
    status: OrderStatus = Field(description="The real current status, from the database")
    eta_seconds: int | None
    delay: DelayOut
    tools_used: list[str]


# ---------- Admin: late orders ----------


class LateOrder(BaseModel):
    order_id: uuid.UUID
    status: OrderStatus
    restaurant_id: uuid.UUID
    rider_id: uuid.UUID | None
    reason: DelayReason
    stage: str
    minutes_in_stage: float
    limit_minutes: float


class LateOrders(BaseModel):
    count: int = Field(description="How many active orders are late (before `limit`)")
    orders: list[LateOrder] = Field(description="Most overdue first")
