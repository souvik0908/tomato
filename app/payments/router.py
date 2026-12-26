"""
Payment webhook endpoint.

Routes only handle HTTP. The signature check runs as a dependency, so a
request with a bad signature is rejected (401) before its body is looked at.
All processing lives in app.payments.service.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from app.config import settings
from app.db import SessionDep
from app.errors import VALIDATION_ERROR, error_docs
from app.payments import service
from app.payments.schemas import WebhookEvent, WebhookResult
from app.payments.signature import verify_signature

router = APIRouter(prefix="/api/payments", tags=["payments"])


async def verify_webhook(
    request: Request,
    x_signature: Annotated[
        str | None,
        Header(
            alias="X-Signature",
            description="`t=<unix seconds>,v1=<hex HMAC-SHA256(secret, \"<t>.<raw body>\")>`",
        ),
    ] = None,
) -> None:
    # The signature covers the exact bytes received, so we check the raw body,
    # not the parsed JSON (re-serialising could change spacing or key order).
    verify_signature(
        x_signature,
        await request.body(),
        settings.webhook_secret,
        settings.webhook_tolerance_seconds,
    )


@router.post(
    "/webhook",
    response_model=WebhookResult,
    dependencies=[Depends(verify_webhook)],
    summary="Payment provider webhook",
    description=(
        "Called by the payment provider, not by users (no login; the signature is the auth).\n\n"
        "**Signature:** `X-Signature: t=<unix>,v1=<hex>` where `v1` is HMAC-SHA256 of "
        "`\"<t>.<raw body>\"` with the webhook secret. The timestamp must be within "
        "`WEBHOOK_TOLERANCE_SECONDS` (default 5 minutes) of server time.\n\n"
        "**Events:**\n"
        "- `payment.succeeded` with `data: {order_id, amount}` marks the order `PAID`. "
        "`amount` must equal the order `total`.\n"
        "- Any other type is recorded and ignored.\n\n"
        "**Idempotent:** an event `id` is processed once. Re-sending it returns `200` with "
        "`duplicate: true` and changes nothing. A payment for an already paid or cancelled "
        "order is recorded (`ALREADY_PAID` / `ORDER_CANCELLED`) without changing the order."
    ),
    responses=error_docs(
        (401, "INVALID_SIGNATURE", "Signature missing, malformed, wrong, or timestamp too old"),
        (404, "ORDER_NOT_FOUND", "payment.succeeded for an order that doesn't exist"),
        (422, "AMOUNT_MISMATCH", "amount differs from the order total (details show both)"),
        VALIDATION_ERROR,
    ),
)
async def payment_webhook(event: WebhookEvent, session: SessionDep):
    result, duplicate = await service.handle_event(session, event)
    return WebhookResult(duplicate=duplicate, result=result)
