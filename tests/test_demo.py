"""A small, fast run of scripts/demo.py (TEST_CASES.md I10.1).

Real registration and login, a real dispatch worker, and the page's /state,
against the app in-process, so the demo can't silently break.
"""

import asyncio

import httpx

from app.config import settings
from app.worker import build_worker, stop_worker
from scripts.demo import Demo, page_app
from scripts.simulate import SimConfig
from tests.helpers import lonely_spot


async def test_small_demo(client, admin_token):  # I10.1 (admin_token: the admin exists)
    cfg = SimConfig(
        base_url="http://test", webhook_secret=settings.webhook_secret,
        orders=6, riders=3, restaurants=2, customers=2, near=lonely_spot(), capacity=2,
        speed=600, ramp_seconds=0.5, ping_seconds=0.2, poll_seconds=0.1,
        delivery_meters=1000, rider_area_meters=1500, timeout_seconds=60,
    )
    demo = Demo(cfg, client, settings.admin_email, settings.admin_password,
                {"customers": 2, "restaurants": 1, "riders": 2})

    worker = build_worker()
    task = asyncio.create_task(worker.async_run())
    watcher = asyncio.create_task(demo.watch())
    try:
        report = await demo.run()
        for _ in range(3):  # let every panel (admin too) see the final statuses
            await asyncio.gather(*(demo.refresh(a) for a in demo.panel_actors))
    finally:
        watcher.cancel()
        await stop_worker(worker)
        task.cancel()

    assert report.errors == {}, report.errors
    assert report.ok and report.delivered == 6

    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=page_app(demo)),
                             base_url="http://page")
    assert "Tomato live demo" in (await page.get("/")).text
    state = (await page.get("/state")).json()

    assert state["stats"]["placed"] == state["stats"]["delivered"] == 6
    assert [p["role"] for p in state["panels"]] == [
        "customer", "customer", "restaurant", "rider", "rider", "admin"]
    # Each user's panel shows their own orders, as the API returned them with their token.
    customer_orders = sum(len(p["items"]) for p in state["panels"] if p["role"] == "customer")
    assert customer_orders == 6
    for panel in state["panels"][:-1]:
        assert all(item["badge"] == "DELIVERED" for item in panel["items"])
    admin = state["panels"][-1]
    assert admin["note"].startswith("DELIVERED 6")  # other tests' late orders are only counted
    assert all(item["title"] != "Order #?" for item in admin["items"])

    log = " | ".join(entry["text"] for entry in state["log"])
    for step in ("registered as a rider and logged in", "Admin logged in", "placed order",
                 "paid (signed webhook)", "accepted order", "READY", "Dispatch offered",
                 "picked up order", "delivered order"):
        assert step in log, step
    assert len(state["map"]["riders"]) == 3 and len(state["map"]["restaurants"]) == 2
