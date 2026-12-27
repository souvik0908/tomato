"""
Templated answers and the "no invented status" guard.

- fallback_answer(): builds an answer from the tools without any LLM. Used
  when no LLM key is set, the LLM fails, or its answer fails the guard.
- invents_status(): checks an LLM answer for claims of a status the order
  hasn't reached (e.g. "has been delivered" while it's on the way), or of
  a cancellation that didn't happen.
"""

import math
import re

from app.orders.state_machine import OrderStatus
from app.support.delays import DelayReason
from app.support.tools import OrderSnapshot

# ---------- Guard ----------

_FORWARD = [
    OrderStatus.PLACED,
    OrderStatus.ACCEPTED,
    OrderStatus.READY,
    OrderStatus.PICKED_UP,
    OrderStatus.DELIVERED,
]
_WORDS = {
    OrderStatus.ACCEPTED: r"accepted",
    OrderStatus.READY: r"ready",
    OrderStatus.PICKED_UP: r"picked[\s_-]?up",
    OrderStatus.DELIVERED: r"delivered",
    OrderStatus.CANCELLED: r"cancell?ed",
}
# "is delivered", "has been delivered", "was already delivered", "it's ready",
# "the rider has picked up"... Negations ("hasn't", "is not") and the future
# ("will be") don't match.
_CLAIM = (
    r"(?:\bhas been|\bhave been|\bhad been|\bhas|\bhave|\bhad|\bwas|\bis|\bgot|'s)\s+"
    r"(?:already\s+|now\s+|just\s+)?"
)
# "Once it's ready, a rider...", "when it's picked up..." describe the future, not a
# claim about now; such clauses (up to the next punctuation) are left out of the check.
_CONDITION = re.compile(r"\b(?:once|when|after|as soon as|if|until|before)\b[^.,;!?]*", re.I)


def _impossible_statuses(actual: OrderStatus) -> list[OrderStatus]:
    """Statuses this order has NOT reached, so the answer must not claim them."""
    if actual == OrderStatus.CANCELLED:
        # Orders can only be cancelled before pickup.
        return [OrderStatus.PICKED_UP, OrderStatus.DELIVERED]
    return [*_FORWARD[_FORWARD.index(actual) + 1:], OrderStatus.CANCELLED]


def invents_status(answer: str, actual: OrderStatus) -> bool:
    answer = _CONDITION.sub("", answer)
    for status in _impossible_statuses(actual):
        if status in _WORDS and re.search(_CLAIM + _WORDS[status] + r"\b", answer, re.I):
            return True
        if re.search(rf"\b{status.value}\b", answer):  # the code itself, e.g. "DELIVERED"
            return True
    return False


# ---------- Templated answers ----------

_LATE_WORDS = re.compile(r"\b(late|delay\w*|why|long|slow|taking|still)\b", re.I)

REASON_TEXT = {
    DelayReason.PAYMENT_PENDING:
        "We haven't received the payment yet, so the restaurant can't start on it.",
    DelayReason.RESTAURANT_SLOW_TO_ACCEPT:
        "The restaurant is taking longer than usual to accept the order.",
    DelayReason.KITCHEN_SLOW: "The restaurant is taking longer than usual to prepare the food.",
    DelayReason.NO_RIDER_AVAILABLE:
        "No rider is free near the restaurant yet; we keep looking.",
    DelayReason.RIDER_OFFERS_DECLINED:
        "The nearby riders we offered it to didn't take it; we're offering it to others.",
    DelayReason.RIDER_SLOW_TO_PICKUP:
        "The rider is taking longer than expected to reach the restaurant.",
    DelayReason.DELIVERY_SLOW: "The delivery is taking longer than expected.",
    DelayReason.RIDER_OFFLINE: "We've temporarily lost the rider's location signal.",
}


def _minutes(seconds: int) -> int:
    return max(1, math.ceil(seconds / 60))


def _clock(value) -> str:
    return value.strftime("%H:%M UTC")


def status_sentence(snap: OrderSnapshot) -> str:
    order, status = snap.order, snap.status
    if status == OrderStatus.PLACED:
        if order.payment_status != "PAID":
            return "Your order is placed and waiting for payment."
        return "Your order is paid and waiting for the restaurant to accept it."
    if status == OrderStatus.ACCEPTED:
        return f"{snap.restaurant_name} is preparing your order."
    if status == OrderStatus.READY and order.rider_id is None:
        return "Your food is ready and we're finding a rider for it."
    if status == OrderStatus.READY:
        text = "A rider is on the way to the restaurant to pick up your order."
    elif status == OrderStatus.PICKED_UP:
        text = "Your rider has picked up your order and is on the way to you."
    elif status == OrderStatus.DELIVERED:
        delivered = next(
            (e.created_at for e in reversed(snap.events) if e.to_status == status), None
        )
        return f"Your order was delivered at {_clock(delivered)}." if delivered else (
            "Your order was delivered."
        )
    else:  # CANCELLED
        reason = f" Reason: {order.cancel_reason}" if order.cancel_reason else ""
        return f"Your order was cancelled.{reason}"
    if snap.eta_seconds is not None:
        text += f" Estimated arrival in about {_minutes(snap.eta_seconds)} minutes."
    return text


def delay_sentence(snap: OrderSnapshot) -> str:
    delay = snap.delay
    if delay.reason is None:  # finished order
        return status_sentence(snap)
    if not delay.late:
        return "No delays so far. " + status_sentence(snap)
    return f"{REASON_TEXT[delay.reason]} {status_sentence(snap)}"


def fallback_answer(snap: OrderSnapshot, question: str) -> tuple[str, list[str]]:
    """(answer, tools whose data it uses). Picks "why is it late?" or "where is
    it?" by keywords. Reads the same snapshot the tools serve."""
    used = ["get_order_status", "get_rider_location"]
    if _LATE_WORDS.search(question):
        return delay_sentence(snap), [*used, "classify_delay"]
    return status_sentence(snap), used
