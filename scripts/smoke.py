"""
Smoke test: one order through the exact public contract, against any URL.

Run it after a deploy to check that the graders' endpoints behave:
- GET /health, /docs
- POST /api/eval/actors (response shape)
- POST /api/orders with Idempotency-Key (a repeat returns the same order)
- POST /api/payments/webhook (signed; a bad signature is refused; a replay is fine)
- POST /api/orders/:id/status (restaurant ACCEPTED, READY; rider PICKED_UP, DELIVERED)
- POST /api/riders/:id/location
- GET /api/riders/:id/offers ({"offers": [{"offer_id", "order_id"}]})
- POST /api/riders/:id/offers/:offerId/accept
- GET /api/orders/:id (rider assigned)
- GET /api/orders/:id/track (SSE: snapshot first, DELIVERED last, then closes)

Needs EVAL_ENABLED=true and a running worker on the server. Prints one line per
check and exits with code 1 on the first failure.

Run:
    uv run python scripts/smoke.py --base-url https://<app>.onrender.com
"""

import argparse
import asyncio
import json
import sys
import uuid

import httpx
from simulate import default_webhook_secret, signature_header


class SmokeFailed(Exception):
    pass


def check(ok: bool, name: str, detail: object = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        raise SmokeFailed(name)


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def read_track(client: httpx.AsyncClient, order_id: str, token: str) -> list[str]:
    """Event names from the tracking stream, until the server closes it."""
    events = []
    async with client.stream("GET", f"/api/orders/{order_id}/track", headers=auth(token),
                             timeout=httpx.Timeout(10, read=120)) as response:
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                events.append(line.split(":", 1)[1].strip())
    return events


async def smoke(base_url: str, secret: str) -> None:
    async with httpx.AsyncClient(base_url=base_url, timeout=60) as client:
        # Render's free tier sleeps; the first request may take about a minute.
        r = await client.get("/health")
        check(r.status_code == 200, "GET /health", r.text)
        r = await client.get("/docs")
        check(r.status_code == 200 and "swagger" in r.text.lower(), "GET /docs", r.status_code)

        r = await client.post("/api/eval/actors", json={
            "riders": 1, "restaurants": 1, "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2,
        })
        actors = r.json() if r.status_code in (200, 201) else {}
        shape = {"riders": ("id", "token", "capacity"), "restaurants": ("id", "token"),
                 "customers": ("id", "token")}
        check(bool(actors) and all(k in actors[t][0] for t, keys in shape.items() for k in keys),
              "POST /api/eval/actors", r.text)
        rider, restaurant, customer = (actors[t][0] for t in ("riders", "restaurants", "customers"))
        pickup = {"lat": restaurant["lat"], "lng": restaurant["lng"]}

        r = await client.post(f"/api/riders/{rider['id']}/location", headers=auth(rider["token"]),
                              json=pickup)
        check(r.is_success, "POST /api/riders/:id/location", r.text)

        key = {"Idempotency-Key": str(uuid.uuid4())}
        body = {
            "restaurant_id": restaurant["id"],
            "items": [{"menu_item_id": restaurant["menu"][0]["id"], "quantity": 1}],
            "delivery": {"lat": pickup["lat"] + 0.01, "lng": pickup["lng"], "address": "Smoke"},
        }
        first = await client.post("/api/orders", headers=auth(customer["token"]) | key, json=body)
        again = await client.post("/api/orders", headers=auth(customer["token"]) | key, json=body)
        check(first.status_code == 201, "POST /api/orders", first.text)
        order = first.json()
        check(again.is_success and again.json()["id"] == order["id"],
              "POST /api/orders again with the same Idempotency-Key: same order", again.text)

        track = asyncio.create_task(read_track(client, order["id"], customer["token"]))

        event = {"id": f"evt_smoke_{uuid.uuid4().hex}", "type": "payment.succeeded",
                 "data": {"order_id": order["id"], "amount": order["total"]}}
        raw = json.dumps(event).encode()
        headers = {"Content-Type": "application/json"}
        r = await client.post("/api/payments/webhook", content=raw,
                              headers=headers | {"X-Signature": "t=1,v1=bad"})
        check(r.status_code in (400, 401), "Webhook with a bad signature is refused", r.status_code)
        for attempt in ("Webhook (signed)", "Webhook replay"):
            r = await client.post("/api/payments/webhook", content=raw,
                                  headers=headers | {"X-Signature": signature_header(secret, raw)})
            check(r.is_success, attempt, r.text)

        async def set_status(token: str, status: str) -> None:
            r = await client.post(f"/api/orders/{order['id']}/status", headers=auth(token),
                                  json={"status": status})
            check(r.is_success, f"Status {status}", r.text)

        await set_status(restaurant["token"], "ACCEPTED")
        await set_status(restaurant["token"], "READY")

        offers = []
        for _ in range(30):  # the worker dispatches in the background
            r = await client.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider["token"]))
            offers = [o for o in r.json().get("offers", []) if o["order_id"] == order["id"]]
            if offers:
                break
            await asyncio.sleep(1)
        check(bool(offers) and "offer_id" in offers[0], "GET /api/riders/:id/offers has the offer")

        r = await client.post(
            f"/api/riders/{rider['id']}/offers/{offers[0]['offer_id']}/accept",
            headers=auth(rider["token"]))
        check(r.is_success, "POST /api/riders/:id/offers/:offerId/accept", r.text)
        r = await client.get(f"/api/orders/{order['id']}", headers=auth(customer["token"]))
        check(r.is_success and r.json()["rider_id"] == rider["id"],
              "GET /api/orders/:id shows the rider", r.text)

        await set_status(rider["token"], "PICKED_UP")
        await set_status(rider["token"], "DELIVERED")

        events = await asyncio.wait_for(track, 60)
        check(events[:1] == ["snapshot"] and events[-1:] == ["status"],
              "GET /api/orders/:id/track streamed snapshot ... status, then closed", events)


def main() -> None:
    p = argparse.ArgumentParser(description="One order through the public contract.")
    p.add_argument("--base-url", required=True, help="e.g. https://<app>.onrender.com")
    p.add_argument("--webhook-secret", default=default_webhook_secret(),
                   help="defaults to WEBHOOK_SECRET from the environment or .env")
    a = p.parse_args()
    try:
        asyncio.run(smoke(a.base_url.rstrip("/"), a.webhook_secret))
    except SmokeFailed:
        sys.exit(1)
    print("All smoke checks passed.")


if __name__ == "__main__":
    main()
