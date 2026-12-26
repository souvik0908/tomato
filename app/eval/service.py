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
"""

import random
import secrets
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.schemas import CustomerRegister, RestaurantRegister, RiderRegister
from app.auth.security import hash_password
from app.auth.service import build_account, issue_tokens
from app.config import settings
from app.eval.schemas import EvalActor, EvalActorsRequest, EvalActorsResponse, EvalRider
from app.geo import random_point_near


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
    # Insert the users now, before the refresh tokens that point at them.
    await session.flush()

    def tokens_for(user) -> dict:
        tokens = issue_tokens(session, user, access_minutes=settings.eval_token_minutes)
        return {"id": user.id, "token": tokens.access_token, "refresh_token": tokens.refresh_token}

    response = EvalActorsResponse(
        riders=[EvalRider(**tokens_for(r), capacity=r.rider.capacity) for r in riders],
        restaurants=[EvalActor(**tokens_for(r)) for r in restaurants],
        customers=[EvalActor(**tokens_for(c)) for c in customers],
    )
    # Everything is saved in one transaction: either all actors exist or none.
    await session.commit()
    return response
