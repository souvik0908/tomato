"""
AI support (M7): answering questions about one order, and the ops delay list.

Answering a question:
1. The caller must be able to see the order (else 404, like GET /api/orders/{id}).
2. Load an OrderSnapshot: status, timeline, rider position, ETA, delay.
3. If an LLM is configured, let it answer using ONLY tool calls to read the
   snapshot (a loop of up to SUPPORT_MAX_TOOL_ROUNDS rounds).
4. Check the LLM's answer (answers.invents_status). If the LLM is off, fails,
   runs out of rounds, or its answer claims a status the order hasn't reached,
   use the templated answer instead.
5. Return the answer plus the real facts (status, ETA, delay) from the server,
   so clients never depend on the model's wording for data.
"""

import json
import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import TokenUser
from app.config import settings
from app.orders.service import get_visible_order
from app.support import llm
from app.support.answers import fallback_answer, invents_status
from app.support.delays import DelayReason, classify, load_delay_facts
from app.support.schemas import AskRequest, AskResponse, LateOrder, LateOrders, delay_out
from app.support.tools import TOOL_SPECS, TOOLS, OrderSnapshot, load_snapshot, run_tool

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are Tomato's food delivery support assistant. You help with ONE order: \
where it is, when it will arrive, and why it may be late. You are talking to the order's {role}.

Rules:
- Learn facts ONLY by calling the tools, for every question. Earlier messages in the \
conversation may be outdated or wrong; never repeat a fact from them without checking.
- Never state a status, time, ETA, location or delay reason that isn't in a tool result. \
If the tools don't say, say you don't know.
- Statuses go PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED, or CANCELLED. Describe \
the current status exactly as get_order_status gives it. Never say the order has reached a \
later stage than that.
- A PLACED order whose payment_status isn't PAID is waiting for payment; say so.
- eta_seconds is an estimate in seconds; say it in whole minutes ("about 12 minutes").
- For "why is it late?", call classify_delay and explain its reason in plain words. If the \
reason is ON_TIME, say the order is on schedule.
- If asked about anything other than this order's progress (refunds, other orders, \
complaints), say you can only help with this order's status and delays.
- Reply in 1 to 3 short, friendly sentences of plain text: no markdown, no emoji. Describe \
the status in everyday words (e.g. "being prepared", "on its way")."""


async def answer_question(session: AsyncSession, user: TokenUser, data: AskRequest) -> AskResponse:
    order = await get_visible_order(session, user, data.order_id)
    snap = await load_snapshot(session, order)

    answer, used, answered_by = None, [], "fallback"
    if llm.llm_enabled():
        answer, used = await _ask_llm(snap, data, user.role)
        if answer is not None:
            answered_by = "llm"
    if answer is None:
        answer, used = fallback_answer(snap, data.question)

    return AskResponse(
        answer=answer,
        answered_by=answered_by,
        order_id=order.id,
        status=snap.status,
        eta_seconds=snap.eta_seconds,
        delay=delay_out(snap.delay),
        tools_used=used,
    )


async def _ask_llm(
    snap: OrderSnapshot, data: AskRequest, role: str
) -> tuple[str | None, list[str]]:
    """The tool-calling loop. Returns (answer, tools used), or (None, ...) if the
    LLM's answer can't be used; the caller then falls back to a template."""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT.format(role=role)},
        *({"role": m.role, "content": m.content} for m in data.history),
        {"role": "user", "content": data.question},
    ]
    used: list[str] = []
    try:
        for _ in range(settings.support_max_tool_rounds):
            reply = await llm.chat(messages, TOOL_SPECS)
            if not reply.tool_calls:
                return _checked(reply.content, snap), used
            messages.append({
                "role": "assistant",
                "content": reply.content,
                "tool_calls": [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.name, "arguments": c.arguments}}
                    for c in reply.tool_calls
                ],
            })
            for call in reply.tool_calls:
                if call.name in TOOLS and call.name not in used:
                    used.append(call.name)
                result = run_tool(snap, call.name)
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)}
                )
        logger.warning("LLM used more than %s tool rounds", settings.support_max_tool_rounds)
    except Exception:
        # Any LLM problem (network, timeout, bad key, odd response) must not
        # break support: the templated answer is always available.
        logger.warning("LLM call failed; using the templated answer", exc_info=True)
    return None, used


def _checked(answer: str | None, snap: OrderSnapshot) -> str | None:
    if not answer or not answer.strip():
        return None
    if invents_status(answer, snap.status):
        logger.warning("LLM answer claimed a wrong status (real: %s): %r", snap.status, answer)
        return None
    return answer.strip()


# ---------- Ops: late orders ----------

async def list_late_orders(
    session: AsyncSession, reason: DelayReason | None, limit: int
) -> LateOrders:
    """Every active order that is late right now, most overdue first."""
    now = datetime.now(UTC)
    late = []
    for facts in await load_delay_facts(session):
        delay = classify(facts, now)
        if delay.late and (reason is None or delay.reason == reason):
            late.append((facts, delay))
    late.sort(key=lambda pair: pair[1].minutes_over, reverse=True)
    return LateOrders(
        count=len(late),
        orders=[
            LateOrder(
                order_id=facts.order_id,
                status=facts.status,
                restaurant_id=facts.restaurant_id,
                rider_id=facts.rider_id,
                reason=delay.reason,
                stage=delay.stage,
                minutes_in_stage=delay.minutes_in_stage,
                limit_minutes=delay.limit_minutes,
            )
            for facts, delay in late[:limit]
        ],
    )
