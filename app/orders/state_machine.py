"""
Order state machine: which status changes are legal, and who may make them.

    PLACED ──► ACCEPTED ──► READY ──► PICKED_UP ──► DELIVERED
      │            │          │
      └────────────┴──────────┴──► CANCELLED

Who may make each change:
    PLACED    → ACCEPTED   restaurant, admin
    ACCEPTED  → READY      restaurant, admin
    READY     → PICKED_UP  assigned rider, admin
    PICKED_UP → DELIVERED  assigned rider, admin
    PLACED    → CANCELLED  customer, restaurant, admin
    ACCEPTED  → CANCELLED  restaurant, admin
    READY     → CANCELLED  admin
    Nobody can cancel after pickup. DELIVERED and CANCELLED are final.

This module is pure logic (no database), so it's easy to read and test.
"""

from enum import StrEnum

from app.auth.models import Role
from app.errors import AppError


class OrderStatus(StrEnum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


# "rider" here means the rider ASSIGNED to the order (checked separately).
ALLOWED_ROLES: dict[tuple[OrderStatus, OrderStatus], set[Role]] = {
    (OrderStatus.PLACED, OrderStatus.ACCEPTED): {Role.RESTAURANT, Role.ADMIN},
    (OrderStatus.ACCEPTED, OrderStatus.READY): {Role.RESTAURANT, Role.ADMIN},
    (OrderStatus.READY, OrderStatus.PICKED_UP): {Role.RIDER, Role.ADMIN},
    (OrderStatus.PICKED_UP, OrderStatus.DELIVERED): {Role.RIDER, Role.ADMIN},
    (OrderStatus.PLACED, OrderStatus.CANCELLED): {Role.CUSTOMER, Role.RESTAURANT, Role.ADMIN},
    (OrderStatus.ACCEPTED, OrderStatus.CANCELLED): {Role.RESTAURANT, Role.ADMIN},
    (OrderStatus.READY, OrderStatus.CANCELLED): {Role.ADMIN},
}


def next_statuses(current: OrderStatus) -> list[str]:
    """All statuses reachable from `current` in one step (by anyone)."""
    return sorted(to for (frm, to) in ALLOWED_ROLES if frm == current)


def check_transition(current: OrderStatus, target: OrderStatus, role: str) -> None:
    """Raises an AppError if `role` may not move an order from `current` to `target`.

    The caller must separately make sure the user is connected to this order
    (its customer, its restaurant, or its assigned rider).
    """
    allowed_roles = ALLOWED_ROLES.get((current, target))
    if allowed_roles is None:
        raise AppError(
            409,
            "INVALID_TRANSITION",
            f"An order cannot go from {current} to {target}",
            {"from": current, "to": target, "allowed_next": next_statuses(current)},
        )
    if role not in allowed_roles:
        raise AppError(
            403,
            "FORBIDDEN",
            f"A {role} cannot move an order from {current} to {target}",
            {"from": current, "to": target, "allowed_roles": sorted(allowed_roles)},
        )
