"""
Order endpoints: place an order, view it, and change its status.

Routes only handle HTTP. All logic lives in app.orders.service.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response, status

from app.auth.dependencies import CurrentUser, require_roles
from app.auth.models import Role
from app.auth.security import TokenUser
from app.db import SessionDep
from app.errors import AUTH_ERRORS, FORBIDDEN_ERROR, VALIDATION_ERROR, AppError, error_docs
from app.orders import service
from app.orders.schemas import OrderCreate, OrderOut, StatusChange, order_out

router = APIRouter(prefix="/api/orders", tags=["orders"])

CustomerUser = Annotated[TokenUser, Depends(require_roles(Role.CUSTOMER))]
ORDER_NOT_FOUND = (404, "ORDER_NOT_FOUND", "No such order, or it isn't yours")


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=OrderOut,
    summary="Place an order",
    description=(
        "Customer only. Places an order with status `PLACED`. The server computes `total`.\n\n"
        "**Items** can be either:\n"
        "- `{menu_item_id, quantity}`: name and price come from the restaurant's menu\n"
        "- `{name, quantity, unit_price}`: a free-form item with its own price\n\n"
        "**Idempotency:** the `Idempotency-Key` header is required. Retrying with the same "
        "key and the same body returns the original order (also `201`, with header "
        "`Idempotent-Replayed: true`) instead of creating a second one. Reusing a key for a "
        "different body returns `409`."
    ),
    responses=error_docs(
        (400, "IDEMPOTENCY_KEY_REQUIRED", "The Idempotency-Key header is missing or empty"),
        *AUTH_ERRORS,
        FORBIDDEN_ERROR,
        (404, "RESTAURANT_NOT_FOUND", "No restaurant with this id"),
        (409, "IDEMPOTENCY_KEY_REUSED", "The key was already used for a different order"),
        (422, "ITEM_NOT_IN_RESTAURANT", "A menu item is unknown or from another restaurant"),
        (422, "ITEM_UNAVAILABLE", "A menu item is switched off"),
        VALIDATION_ERROR,
    ),
)
async def create_order(
    data: OrderCreate,
    user: CustomerUser,
    session: SessionDep,
    response: Response,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            max_length=255,
            description="Unique per order attempt, e.g. a UUID. Reuse it when retrying.",
        ),
    ] = None,
):
    if not idempotency_key or not idempotency_key.strip():
        raise AppError(400, "IDEMPOTENCY_KEY_REQUIRED", "The Idempotency-Key header is required")

    order, replayed = await service.create_order(session, user.id, idempotency_key.strip(), data)
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return order_out(order)


@router.get(
    "/{order_id}",
    response_model=OrderOut,
    summary="View an order",
    description=(
        "The order's customer, its restaurant, its assigned rider, or an admin. "
        "Anyone else gets `404`, as if the order didn't exist."
    ),
    responses=error_docs(*AUTH_ERRORS, ORDER_NOT_FOUND),
)
async def get_order(order_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    return order_out(await service.get_visible_order(session, user, order_id))


@router.post(
    "/{order_id}/status",
    response_model=OrderOut,
    summary="Change an order's status",
    description=(
        "Moves the order to a new status. Legal changes and who may make them:\n\n"
        "| From | To | Who |\n|---|---|---|\n"
        "| PLACED | ACCEPTED | restaurant, admin |\n"
        "| ACCEPTED | READY | restaurant, admin |\n"
        "| READY | PICKED_UP | assigned rider, admin |\n"
        "| PICKED_UP | DELIVERED | assigned rider, admin |\n"
        "| PLACED | CANCELLED | customer, restaurant, admin |\n"
        "| ACCEPTED | CANCELLED | restaurant, admin |\n"
        "| READY | CANCELLED | admin |\n\n"
        "Nobody can cancel after pickup. `DELIVERED` and `CANCELLED` are final. "
        "`reason` is optional (stored as the cancel reason when cancelling).\n\n"
        "**Payment:** `PLACED → ACCEPTED` needs `payment_status: PAID` (set by the payment "
        "webhook), for every role including admin."
    ),
    responses=error_docs(
        *AUTH_ERRORS,
        (403, "FORBIDDEN", "Your role can't make this change (details list who can)"),
        ORDER_NOT_FOUND,
        (409, "INVALID_TRANSITION", "This change isn't legal from the current status"),
        (409, "PAYMENT_REQUIRED", "The order isn't paid yet, so it can't be accepted"),
        (409, "STATUS_CONFLICT", "Someone else changed the status at the same moment"),
        VALIDATION_ERROR,
    ),
)
async def change_status(
    order_id: uuid.UUID, data: StatusChange, user: CurrentUser, session: SessionDep
):
    order = await service.change_status(session, user, order_id, data.status, data.reason)
    return order_out(order)
