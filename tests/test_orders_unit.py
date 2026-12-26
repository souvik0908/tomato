"""Unit tests for the order state machine and helpers (TEST_CASES.md U2.1 to U2.7)."""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.auth.security import TokenUser
from app.errors import AppError
from app.orders.models import Order, OrderItem
from app.orders.schemas import OrderCreate, order_out
from app.orders.service import can_see, hash_request
from app.orders.state_machine import ALLOWED_ROLES, OrderStatus, check_transition
from tests.helpers import DELIVERY, order_headers

S = OrderStatus


@pytest.mark.parametrize(
    ("current", "target", "role"),
    [(frm, to, role) for (frm, to), roles in ALLOWED_ROLES.items() for role in roles],
)
def test_legal_transitions_pass(current, target, role):  # U2.1
    check_transition(current, target, role)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.PLACED, S.READY),
        (S.PLACED, S.DELIVERED),
        (S.READY, S.ACCEPTED),
        (S.PICKED_UP, S.CANCELLED),
        (S.DELIVERED, S.CANCELLED),
        (S.CANCELLED, S.PLACED),
        (S.PLACED, S.PLACED),
    ],
)
def test_illegal_transitions_are_rejected(current, target):  # U2.2
    with pytest.raises(AppError) as error:
        check_transition(current, target, "admin")
    assert (error.value.status_code, error.value.code) == (409, "INVALID_TRANSITION")
    assert "allowed_next" in error.value.details


@pytest.mark.parametrize(
    ("current", "target", "role"),
    [
        (S.PLACED, S.ACCEPTED, "customer"),
        (S.ACCEPTED, S.CANCELLED, "customer"),
        (S.READY, S.CANCELLED, "restaurant"),
        (S.READY, S.PICKED_UP, "restaurant"),
        (S.PLACED, S.ACCEPTED, "rider"),
    ],
)
def test_wrong_role_is_forbidden(current, target, role):  # U2.3
    with pytest.raises(AppError) as error:
        check_transition(current, target, role)
    assert (error.value.status_code, error.value.code) == (403, "FORBIDDEN")
    assert "allowed_roles" in error.value.details


def test_request_hash():  # U2.4
    restaurant_id, item_id = str(uuid.uuid4()), str(uuid.uuid4())
    body = {"restaurant_id": restaurant_id, "delivery": DELIVERY,
            "items": [{"menu_item_id": item_id, "quantity": 2}]}
    reordered = json.loads(json.dumps(dict(reversed(list(body.items())))))
    changed = {**body, "items": [{"menu_item_id": item_id, "quantity": 3}]}

    assert hash_request(OrderCreate(**body)) == hash_request(OrderCreate(**reordered))
    assert hash_request(OrderCreate(**body)) != hash_request(OrderCreate(**changed))


def test_can_see():  # U2.5
    customer, restaurant, rider = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    order = Order(customer_id=customer, restaurant_id=restaurant, rider_id=rider)

    assert can_see(TokenUser(uuid.uuid4(), "admin"), order)
    assert can_see(TokenUser(customer, "customer"), order)
    assert can_see(TokenUser(restaurant, "restaurant"), order)
    assert can_see(TokenUser(rider, "rider"), order)

    assert not can_see(TokenUser(uuid.uuid4(), "customer"), order)
    assert not can_see(TokenUser(uuid.uuid4(), "restaurant"), order)
    assert not can_see(TokenUser(uuid.uuid4(), "rider"), order)
    # A rider can't see an order that has no rider yet.
    assert not can_see(TokenUser(rider, "rider"), Order(customer_id=customer, rider_id=None))


def test_order_json_uses_plain_numbers():  # U2.6
    now = datetime.now(UTC)
    order = Order(
        id=uuid.uuid4(), customer_id=uuid.uuid4(), restaurant_id=uuid.uuid4(), rider_id=None,
        status="PLACED", total=Decimal("530.50"), payment_status="UNPAID",
        delivery_lat=1.0, delivery_lng=2.0,
        delivery_address="x", cancel_reason=None, created_at=now, updated_at=now,
        items=[
            OrderItem(menu_item_id=None, name="A", unit_price=Decimal("250.00"), quantity=2),
            OrderItem(menu_item_id=None, name="B", unit_price=Decimal("30.50"), quantity=1),
        ],
    )
    body = json.loads(order_out(order).model_dump_json())

    assert body["total"] == 530.5
    assert [item["line_total"] for item in body["items"]] == [500.0, 30.5]


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"name": "A", "quantity": 0, "unit_price": 10}],
        [{"name": "A", "quantity": 51, "unit_price": 10}],
        [{"name": "A", "quantity": 1, "unit_price": 0}],
        [{"name": "A", "quantity": 1, "unit_price": 1.005}],
        [{"menu_item_id": str(uuid.uuid4()), "name": "A", "quantity": 1}],
        None,  # missing delivery (items are fine)
    ],
    ids=["empty", "qty-0", "qty-51", "price-0", "price-3-decimals", "both-kinds", "no-delivery"],
)
async def test_order_validation(client, make_actors, items):  # U2.7
    actors = await make_actors(riders=0)
    body = {"restaurant_id": actors["restaurants"][0]["id"], "delivery": DELIVERY}
    if items is None:
        body = {"restaurant_id": body["restaurant_id"],
                "items": [{"name": "A", "quantity": 1, "unit_price": 10}]}
    else:
        body["items"] = items

    response = await client.post(
        "/api/orders", json=body, headers=order_headers(actors["customers"][0]["token"])
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
