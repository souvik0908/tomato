"""Fixed demo logins for reviewers (TEST_CASES.md I10.2)."""

from sqlalchemy import delete, func, select

from app.auth.models import User
from app.config import settings
from app.db import SessionLocal
from app.eval.demo_accounts import demo_accounts, ensure_demo_accounts
from app.menu.models import MenuItem

EMAILS = [a.email for a in demo_accounts("unused-password")]


async def test_demo_accounts(client, monkeypatch):  # I10.2
    monkeypatch.setattr(settings, "demo_password", "demo-test-password")
    async with SessionLocal() as session:
        ids = list(await session.scalars(select(User.id).where(User.email.in_(EMAILS))))
        await session.execute(delete(MenuItem).where(MenuItem.restaurant_id.in_(ids)))
        await session.execute(delete(User).where(User.email.in_(EMAILS)))
        await session.commit()

    for _ in range(2):  # a restart changes nothing
        async with SessionLocal() as session:
            await ensure_demo_accounts(session)

    async with SessionLocal() as session:
        assert await session.scalar(
            select(func.count()).select_from(User).where(User.email.in_(EMAILS))) == 3

    roles = {}
    for email in EMAILS:
        r = await client.post("/api/auth/login",
                              json={"email": email, "password": "demo-test-password"})
        assert r.status_code == 200, r.text
        roles[r.json()["user"]["role"]] = r.json()["user"]
    assert sorted(roles) == ["customer", "restaurant", "rider"]

    menu = await client.get(f"/api/restaurants/{roles['restaurant']['id']}/menu",
                            headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert {i["name"] for i in menu.json()["items"]} == {
        "Chicken Biryani", "Paneer Roll", "Mango Lassi"}
