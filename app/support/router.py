"""
AI support endpoint and the ops delay list.

Routes only handle HTTP. All logic lives in app.support.service.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.auth.dependencies import CurrentUser, require_roles
from app.auth.models import Role
from app.auth.security import TokenUser
from app.db import SessionDep
from app.errors import AUTH_ERRORS, FORBIDDEN_ERROR, VALIDATION_ERROR, error_docs
from app.support import service
from app.support.delays import DelayReason
from app.support.schemas import AskRequest, AskResponse, LateOrders

router = APIRouter(tags=["support"])

AdminUser = Annotated[TokenUser, Depends(require_roles(Role.ADMIN))]


@router.post(
    "/api/support/ask",
    response_model=AskResponse,
    summary="Ask about an order (AI support)",
    description=(
        "Answers questions like \"where is my order?\" and \"why is it late?\" about one order, "
        "from real order data only. Open to the order's customer, restaurant, assigned rider, "
        "or an admin; anyone else gets `404`.\n\n"
        "**How:** an LLM reads the order through tool calls (status, rider location and ETA, "
        "timeline, delay classification), never from its own memory. Its answer is checked: "
        "if it claims a status the order hasn't reached, a templated answer is returned "
        "instead. Without an LLM key, or if the LLM fails, the templated answer is used too "
        "(`answered_by: fallback`).\n\n"
        "**Conversation:** send earlier messages in `history` (oldest first). Each request is "
        "about one order.\n\n"
        "`status`, `eta_seconds` and `delay` always come straight from the server's data."
    ),
    responses=error_docs(
        *AUTH_ERRORS,
        (404, "ORDER_NOT_FOUND", "No such order, or it isn't yours"),
        VALIDATION_ERROR,
    ),
)
async def ask(data: AskRequest, user: CurrentUser, session: SessionDep):
    return await service.answer_question(session, user, data)


@router.get(
    "/api/admin/delays",
    response_model=LateOrders,
    summary="Late orders right now (ops)",
    description=(
        "Admin only. Active orders that have spent longer in their current stage than its "
        "limit (set in `.env`), with the reason, most overdue first.\n\n"
        "| Reason | Meaning |\n|---|---|\n"
        "| `PAYMENT_PENDING` | placed but not paid |\n"
        "| `RESTAURANT_SLOW_TO_ACCEPT` | paid, restaurant hasn't accepted |\n"
        "| `KITCHEN_SLOW` | accepted, food not ready |\n"
        "| `NO_RIDER_AVAILABLE` | ready, no free rider nearby |\n"
        "| `RIDER_OFFERS_DECLINED` | ready, riders rejected or ignored the offers |\n"
        "| `RIDER_SLOW_TO_PICKUP` | rider assigned, not picked up |\n"
        "| `DELIVERY_SLOW` | picked up, longer than ETA + slack |\n"
        "| `RIDER_OFFLINE` | as the last two, but the rider stopped sending locations |"
    ),
    responses=error_docs(*AUTH_ERRORS, FORBIDDEN_ERROR, VALIDATION_ERROR),
)
async def late_orders(
    user: AdminUser,
    session: SessionDep,
    reason: Annotated[DelayReason | None, Query(description="Only this reason")] = None,
    limit: Annotated[int, Query(ge=1, le=500, description="Most orders to return")] = 100,
):
    return await service.list_late_orders(session, reason, limit)
