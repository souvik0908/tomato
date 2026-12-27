"""
Fixed demo accounts, so reviewers can log in to a deployment and try each role.

With DEMO_ACCOUNTS_ENABLED=true, startup makes sure these exist (all with
DEMO_PASSWORD, which is meant to be published, e.g. in the README):
- demo-customer@tomato-demo.com
- demo-restaurant@tomato-demo.com (with the same 3-dish menu as eval restaurants)
- demo-rider@tomato-demo.com (capacity 2; online once it sends a location ping)

They're built exactly like registered accounts (same schemas and services).
Accounts that already exist are left alone, so restarts change nothing.
The admin is not one of them: it comes from ADMIN_EMAIL / ADMIN_PASSWORD.
"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.schemas import CustomerRegister, RestaurantRegister, RiderRegister
from app.auth.security import hash_password
from app.auth.service import build_account
from app.config import settings
from app.eval.service import SEED_MENU
from app.menu.service import build_menu_item

# Central Kolkata; any city works, orders only need the restaurant and the customer nearby.
RESTAURANT_SPOT = (22.5726, 88.3639)


def demo_accounts(password: str) -> list:
    return [
        CustomerRegister(role="customer", email="demo-customer@tomato-demo.com",
                         password=password, name="Demo Customer", phone="+919800000001"),
        RestaurantRegister(role="restaurant", email="demo-restaurant@tomato-demo.com",
                           password=password, name="Demo Restaurant",
                           address="1 Park Street, Kolkata",
                           lat=RESTAURANT_SPOT[0], lng=RESTAURANT_SPOT[1]),
        RiderRegister(role="rider", email="demo-rider@tomato-demo.com", password=password,
                      name="Demo Rider", capacity=2),
    ]


async def ensure_demo_accounts(session: AsyncSession) -> None:
    """Creates whichever demo accounts are missing. Runs at startup."""
    accounts = demo_accounts(settings.demo_password)
    existing = set(await session.scalars(
        select(User.email).where(User.email.in_([a.email for a in accounts]))))
    missing = [a for a in accounts if a.email not in existing]
    if not missing:
        return

    password_hash = await hash_password(settings.demo_password)
    users = [build_account(a, password_hash) for a in missing]
    session.add_all(users)
    try:
        await session.flush()
        session.add_all([build_menu_item(u.id, dish) for u in users if u.role == "restaurant"
                         for dish in SEED_MENU])
        await session.commit()
    except IntegrityError:
        # Another instance created them at the same moment.
        await session.rollback()
