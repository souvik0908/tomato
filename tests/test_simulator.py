"""A small, fast run of scripts/simulate.py (TEST_CASES.md I8.6).

Same code as the real 200-order run, just smaller and much faster, against
the app in-process with a real dispatch worker, so the script can't silently
break.
"""

import asyncio

from app.config import settings
from app.worker import build_worker, stop_worker
from scripts.simulate import SimConfig, simulate
from tests.helpers import lonely_spot


async def test_small_simulation(client, monkeypatch):  # I8.6
    monkeypatch.setattr(settings, "eval_enabled", True)
    cfg = SimConfig(
        base_url="http://test",
        webhook_secret=settings.webhook_secret,
        orders=8, riders=4, restaurants=2, customers=3,
        near=lonely_spot(), capacity=2,
        speed=600, ramp_seconds=0.5, ping_seconds=0.2, poll_seconds=0.1,
        delivery_meters=1000, timeout_seconds=60,
    )

    worker = build_worker()
    task = asyncio.create_task(worker.async_run())
    try:
        report = await simulate(cfg, client)
    finally:
        await stop_worker(worker)
        task.cancel()

    assert report.errors == {}, report.errors
    assert report.orders_placed == report.delivered == 8
    assert report.two_riders == report.over_capacity == report.rider_mismatch == []
    assert len(report.assign_seconds) == 8
    assert report.ok
