"""
Creates test actors (riders, restaurants, customers) for automated tests.

Every actor is built with the same registration schemas and service functions
as POST /api/auth/register, so eval actors are real, normal accounts.

Two differences from normal registration, both for speed and convenience:
- One random password is generated and hashed once for the whole batch.
  Password hashing is deliberately slow (tens of ms), so hashing hundreds of
  passwords would make the hook slow. Nobody ever sees this password; eval
  actors use the returned tokens instead of logging in.
- Access tokens use EVAL_TOKEN_MINUTES instead of the normal lifetime, so long
  test runs don't hit expired tokens.

Every eval restaurant also gets a small seeded menu (built with the same menu
service as POST /api/restaurants/me/menu), so orders can use menu items.

Every eval rider is placed near `near` and recorded as if they had just sent
a location ping (same rider location service), so they are online and can be
offered orders straight away. Like any rider, they go offline after
RIDER_OFFLINE_SECONDS without a ping.
"""

import asyncio
import random
import secrets
import uuid
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.schemas import CustomerRegister, RestaurantRegister, RiderRegister
from app.auth.security import hash_password
from app.auth.service import build_account, issue_tokens
from app.config import settings
from app.eval.schemas import (
    EvalActor,
    EvalActorsRequest,
    EvalActorsResponse,
    EvalMenuItem,
    EvalRestaurant,
    EvalRider,
)
from app.geo import MAX_GEO_LAT, random_point_near
from app.menu.schemas import MenuItemCreate
from app.menu.service import build_menu_item
from app.riders.service import record_ping

SEED_MENU = [
    MenuItemCreate(name="Chicken Biryani", price=Decimal("250.00")),
    MenuItemCreate(name="Paneer Roll", price=Decimal("120.00")),
    MenuItemCreate(name="Mango Lassi", price=Decimal("60.00")),
]


def _spot_near(lat: float, lng: float) -> tuple[float, float]:
    """A random point near (lat, lng), kept inside the latitudes Redis GEO can store."""
    spot_lat, spot_lng = random_point_near(lat, lng, settings.eval_spread_meters)
    return max(-MAX_GEO_LAT, min(MAX_GEO_LAT, spot_lat)), spot_lng


def eval_email(role: str) -> str:
    return f"eval-{role}-{uuid.uuid4().hex[:12]}@tomato-eval.com"


async def create_eval_actors(session: AsyncSession, req: EvalActorsRequest) -> EvalActorsResponse:
    shared_password = secrets.token_urlsafe(24)
    password_hash = await hash_password(shared_password)

    restaurants = []
    for n in range(1, req.restaurants + 1):
        lat, lng = random_point_near(req.near.lat, req.near.lng, settings.eval_spread_meters)
        data = RestaurantRegister(
            role="restaurant",
            email=eval_email("restaurant"),
            password=shared_password,
            name=f"Eval Restaurant {n}",
            address=f"Eval address {n}",
            lat=lat,
            lng=lng,
        )
        restaurants.append(build_account(data, password_hash))

    riders = [
        build_account(
            RiderRegister(
                role="rider",
                email=eval_email("rider"),
                password=shared_password,
                name=f"Eval Rider {n}",
                capacity=req.rider_capacity,
            ),
            password_hash,
        )
        for n in range(1, req.riders + 1)
    ]

    customers = [
        build_account(
            CustomerRegister(
                role="customer",
                email=eval_email("customer"),
                password=shared_password,
                name=f"Eval Customer {n}",
                phone=f"+91{random.randint(6_000_000_000, 9_999_999_999)}",
            ),
            password_hash,
        )
        for n in range(1, req.customers + 1)
    ]

    session.add_all(restaurants + riders + customers)
    # Insert the users now, before the rows that point at them (tokens, menu items).
    await session.flush()

    menus = {r.id: [build_menu_item(r.id, dish) for dish in SEED_MENU] for r in restaurants}
    session.add_all([item for items in menus.values() for item in items])

    def tokens_for(user) -> dict:
        tokens = issue_tokens(session, user, access_minutes=settings.eval_token_minutes)
        return {"id": user.id, "token": tokens.access_token, "refresh_token": tokens.refresh_token}

    rider_spots = {r.id: _spot_near(req.near.lat, req.near.lng) for r in riders}

    response = EvalActorsResponse(
        riders=[
            EvalRider(
                **tokens_for(r),
                capacity=r.rider.capacity,
                lat=rider_spots[r.id][0],
                lng=rider_spots[r.id][1],
            )
            for r in riders
        ],
        restaurants=[
            EvalRestaurant(
                **tokens_for(r),
                lat=r.restaurant.lat,
                lng=r.restaurant.lng,
                menu=[EvalMenuItem(id=i.id, name=i.name, price=i.price) for i in menus[r.id]],
            )
            for r in restaurants
        ],
        customers=[EvalActor(**tokens_for(c)) for c in customers],
    )
    # Everything is saved in one transaction: either all actors exist or none.
    await session.commit()

    # Only after the riders exist: put them on the map, online.
    await asyncio.gather(
        *(record_ping(rider_id, lat, lng) for rider_id, (lat, lng) in rider_spots.items())
    )
    return response
