"""
Tomato simulator (G2): 200 orders and 100 moving riders, end to end over HTTP.

It plays every role against a running server, using only the public API:
- creates restaurants, customers and riders with the eval hook (POST /api/eval/actors)
- customers place orders, spread over --ramp seconds, and pay through the
  signed payment webhook (acting as the payment provider)
- restaurants accept each order, "cook" it, and mark it READY
- riders start anywhere within --rider-area of --near, then
  ping their location every --ping-seconds (5, like real riders), look
  for offers and accept every one, ride to the restaurant, mark the order
  PICKED_UP, ride to the customer and mark it DELIVERED. Idle riders wander.

Time: --speed makes riders move and kitchens cook that many times faster than
real life, so a run takes minutes instead of hours. Dispatch itself, offer
timeouts and pings run at their real pace.

At the end it prints a summary and checks the brief's promises from the
outside. The exit code is 1 if any check fails:
- no order was accepted by two riders
- no rider ever held more orders than their capacity
- the server's rider for each order is the one who accepted it
- every order was delivered before --timeout

The server needs EVAL_ENABLED=true, a running dispatch worker
(RUN_WORKER_IN_API=true, or `uv run arq app.worker.WorkerSettings`), and the
same webhook secret the simulator signs with.

Run:
    uv run python scripts/simulate.py --base-url http://localhost:8010
    uv run python scripts/simulate.py --base-url https://<app>.onrender.com --orders 50
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import os
import random
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field

import httpx

METERS_PER_DEGREE_LAT = 111_320
ARRIVED_METERS = 30  # a rider this close to a stop has arrived

Point = tuple[float, float]


# ---------- Settings and results ----------


@dataclass
class SimConfig:
    base_url: str
    webhook_secret: str
    orders: int = 200
    riders: int = 100
    restaurants: int = 20
    customers: int = 100
    near: Point = (22.5726, 88.3639)  # Kolkata
    capacity: int = 2
    speed: float = 10.0  # riders move and kitchens cook this many times faster
    ramp_seconds: float = 60.0  # orders are placed evenly over this long
    ping_seconds: float = 5.0
    poll_seconds: float = 1.0  # how often a rider checks for offers
    rider_kmh: float = 20.0
    cook_minutes: tuple[float, float] = (5.0, 15.0)
    delivery_meters: float = 3000.0  # customers live within this of the restaurant
    rider_area_meters: float = 2000.0  # riders start and wander within this of `near`
    timeout_seconds: float = 900.0


@dataclass
class SimOrder:
    id: str
    customer_token: str
    pickup: Point
    dropoff: Point
    placed_at: float
    ready_at: float | None = None
    accepted_at: float | None = None
    delivered_at: float | None = None
    rider_id: str | None = None
    picked_up: bool = False
    failed: bool = False  # a step was refused; nobody waits for this order any more

    @property
    def open(self) -> bool:
        return self.delivered_at is None and not self.failed


@dataclass
class SimRider:
    id: str
    token: str
    capacity: int
    position: Point
    jobs: list[SimOrder] = field(default_factory=list)
    wander_to: Point | None = None


@dataclass
class Report:
    orders_placed: int = 0
    delivered: int = 0
    stuck: Counter = field(default_factory=Counter)  # final status of undelivered orders
    offers_seen: set = field(default_factory=set)
    offers_accepted: int = 0
    batched: int = 0  # accepted offers that joined an order the rider already had
    surge: int = 0  # accepted offers that reached the rider through the surge radius
    accept_refused: Counter = field(default_factory=Counter)  # error code -> count
    foreign_offers: int = 0  # offers for orders this run didn't place (ignored)
    errors: Counter = field(default_factory=Counter)  # unexpected responses
    # Broken promises, one message each.
    two_riders: list[str] = field(default_factory=list)
    over_capacity: list[str] = field(default_factory=list)
    rider_mismatch: list[str] = field(default_factory=list)
    assign_seconds: list[float] = field(default_factory=list)  # READY -> accepted
    delivery_seconds: list[float] = field(default_factory=list)  # placed -> delivered
    duration: float = 0.0

    def checks(self) -> list[tuple[str, bool]]:
        return [
            ("no order went to two riders", not self.two_riders),
            ("no rider held more than their capacity", not self.over_capacity),
            ("server agrees on every order's rider", not self.rider_mismatch),
            ("every order delivered", self.delivered == self.orders_placed > 0),
        ]

    @property
    def ok(self) -> bool:
        return all(passed for _, passed in self.checks())


# ---------- Small helpers ----------


def distance(a: Point, b: Point) -> float:
    """Meters between two points (flat-earth approximation, fine within a city)."""
    dlat = (b[0] - a[0]) * METERS_PER_DEGREE_LAT
    dlng = (b[1] - a[1]) * METERS_PER_DEGREE_LAT * math.cos(math.radians(a[0]))
    return math.hypot(dlat, dlng)


def step_towards(a: Point, b: Point, meters: float) -> Point:
    """The point `meters` from a towards b (or b itself if it's closer)."""
    total = distance(a, b)
    if total <= meters:
        return b
    f = meters / total
    return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f


def point_near(center: Point, max_meters: float) -> Point:
    """A random point within max_meters of center."""
    r = max_meters * math.sqrt(random.random())
    angle = random.uniform(0, 2 * math.pi)
    dlat = r * math.cos(angle) / METERS_PER_DEGREE_LAT
    dlng = r * math.sin(angle) / (METERS_PER_DEGREE_LAT * math.cos(math.radians(center[0])))
    return center[0] + dlat, center[1] + dlng


def signature_header(secret: str, body: bytes) -> str:
    """X-Signature exactly as the payment provider builds it."""
    t = int(time.time())
    digest = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def error_code(response: httpx.Response) -> str:
    try:
        return response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return "?"


# ---------- The simulation ----------


class Simulation:
    def __init__(self, cfg: SimConfig, client: httpx.AsyncClient):
        self.cfg = cfg
        self.client = client
        self.report = Report()
        self.orders: dict[str, SimOrder] = {}
        self.riders: list[SimRider] = []
        self.restaurants: list[dict] = []
        self.customers: list[dict] = []
        self.finished = asyncio.Event()

    async def call(self, method: str, path: str, token: str | None, label: str,
                   ok: tuple[int, ...] = (200, 201), **kwargs) -> httpx.Response | None:
        """One API call. Unexpected answers are counted under `label`, and give None."""
        headers = kwargs.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = await self.client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            self.report.errors[f"{label}: {type(exc).__name__}"] += 1
            return None
        if response.status_code not in ok:
            self.report.errors[f"{label}: {response.status_code} {error_code(response)}"] += 1
            return None
        return response

    # ----- Setup -----

    async def create_actors(self) -> None:
        cfg = self.cfg
        response = await self.call("POST", "/api/eval/actors", None, "eval hook", json={
            "riders": cfg.riders, "restaurants": cfg.restaurants, "customers": cfg.customers,
            "near": {"lat": cfg.near[0], "lng": cfg.near[1]}, "rider_capacity": cfg.capacity,
        })
        if response is None:
            raise SystemExit(f"Eval hook failed ({dict(self.report.errors)}). "
                             "Is EVAL_ENABLED=true on the server?")
        actors = response.json()
        self.restaurants = actors["restaurants"]
        self.customers = actors["customers"]
        self.riders = [
            # Each rider starts at a random spot in the rider area (sent with their first ping).
            SimRider(r["id"], r["token"], r["capacity"],
                     point_near(cfg.near, cfg.rider_area_meters))
            for r in actors["riders"]
        ]

    # ----- Customers and restaurants -----

    async def run_order(self, n: int) -> None:
        cfg = self.cfg
        await asyncio.sleep(cfg.ramp_seconds * n / cfg.orders)
        restaurant = random.choice(self.restaurants)
        customer = random.choice(self.customers)
        pickup = (restaurant["lat"], restaurant["lng"])
        dropoff = point_near(pickup, cfg.delivery_meters)
        dish = random.choice(restaurant["menu"])

        created = await self.call(
            "POST", "/api/orders", customer["token"], "place order",
            headers={"Idempotency-Key": str(uuid.uuid4())},
            json={
                "restaurant_id": restaurant["id"],
                "items": [{"menu_item_id": dish["id"], "quantity": random.randint(1, 2)}],
                "delivery": {"lat": dropoff[0], "lng": dropoff[1], "address": f"Sim home {n}"},
            },
        )
        if created is None:
            return
        data = created.json()
        order = SimOrder(data["id"], customer["token"], pickup, dropoff, time.monotonic())
        self.orders[order.id] = order
        self.report.orders_placed += 1

        if not (await self.pay(order.id, data["total"])
                and await self.set_status(order.id, restaurant["token"], "ACCEPTED")):
            order.failed = True
            return
        await asyncio.sleep(random.uniform(*cfg.cook_minutes) * 60 / cfg.speed)
        order.ready_at = time.monotonic()
        if not await self.set_status(order.id, restaurant["token"], "READY"):
            order.failed = True

    async def pay(self, order_id: str, amount) -> bool:
        event = {"id": f"evt_sim_{uuid.uuid4().hex}", "type": "payment.succeeded",
                 "data": {"order_id": order_id, "amount": amount}}
        body = json.dumps(event).encode()
        response = await self.call(
            "POST", "/api/payments/webhook", None, "payment webhook", content=body,
            headers={"Content-Type": "application/json",
                     "X-Signature": signature_header(self.cfg.webhook_secret, body)},
        )
        return response is not None

    async def set_status(self, order_id: str, token: str, status: str) -> bool:
        response = await self.call("POST", f"/api/orders/{order_id}/status", token,
                                   f"status {status}", json={"status": status})
        return response is not None

    # ----- Riders -----

    async def run_rider(self, rider: SimRider) -> None:
        cfg = self.cfg
        meters_per_second = cfg.rider_kmh / 3.6 * cfg.speed
        last_move = time.monotonic()
        next_ping = 0.0
        # Start at a random moment, so 100 riders don't all ping together.
        await asyncio.sleep(random.uniform(0, cfg.poll_seconds))
        while not self.finished.is_set():
            now = time.monotonic()
            travelled = meters_per_second * (now - last_move)
            rider.position = step_towards(rider.position, self.next_stop(rider), travelled)
            last_move = now
            await self.handle_arrivals(rider)

            if now >= next_ping:
                next_ping = now + cfg.ping_seconds
                await self.call("POST", f"/api/riders/{rider.id}/location", rider.token, "ping",
                                json={"lat": rider.position[0], "lng": rider.position[1]})
            await self.take_offers(rider)
            await asyncio.sleep(cfg.poll_seconds)

    def next_stop(self, rider: SimRider) -> Point:
        """The nearest restaurant or customer the rider still has to visit, or a wander spot."""
        stops = [job.dropoff if job.picked_up else job.pickup for job in rider.jobs]
        if stops:
            return min(stops, key=lambda stop: distance(rider.position, stop))
        if rider.wander_to is None or distance(rider.position, rider.wander_to) < ARRIVED_METERS:
            rider.wander_to = point_near(self.cfg.near, self.cfg.rider_area_meters)
        return rider.wander_to

    async def handle_arrivals(self, rider: SimRider) -> None:
        for job in list(rider.jobs):
            if not job.picked_up and distance(rider.position, job.pickup) < ARRIVED_METERS:
                if await self.set_status(job.id, rider.token, "PICKED_UP"):
                    job.picked_up = True
                else:
                    rider.jobs.remove(job)  # give up; it shows as stuck at the end
                    job.failed = True
            elif job.picked_up and distance(rider.position, job.dropoff) < ARRIVED_METERS:
                rider.jobs.remove(job)
                if await self.set_status(job.id, rider.token, "DELIVERED"):
                    job.delivered_at = time.monotonic()
                    self.report.delivery_seconds.append(job.delivered_at - job.placed_at)
                else:
                    job.failed = True

    async def take_offers(self, rider: SimRider) -> None:
        listed = await self.call("GET", f"/api/riders/{rider.id}/offers", rider.token, "offers")
        if listed is None:
            return
        for offer in listed.json()["offers"]:
            order = self.orders.get(offer["order_id"])
            if order is None:
                self.report.foreign_offers += 1
                continue
            self.report.offers_seen.add(offer["offer_id"])
            response = await self.call(
                "POST", f"/api/riders/{rider.id}/offers/{offer['offer_id']}/accept",
                rider.token, "accept", ok=(200, 409),
            )
            if response is None:
                continue
            if response.status_code == 409:
                self.report.accept_refused[error_code(response)] += 1
                continue
            if offer.get("batch_with_order_id"):
                self.report.batched += 1
            if offer.get("surge"):
                self.report.surge += 1
            self.accepted(rider, order)

    def accepted(self, rider: SimRider, order: SimOrder) -> None:
        """The server gave this order to this rider. Check the brief's two promises."""
        report = self.report
        report.offers_accepted += 1
        if order.rider_id is not None:
            report.two_riders.append(
                f"order {order.id} accepted by rider {order.rider_id} and rider {rider.id}"
            )
        order.rider_id = rider.id
        order.accepted_at = time.monotonic()
        if order.ready_at is not None:
            report.assign_seconds.append(order.accepted_at - order.ready_at)
        rider.jobs.append(order)
        if len(rider.jobs) > rider.capacity:
            report.over_capacity.append(
                f"rider {rider.id} holds {len(rider.jobs)} orders (capacity {rider.capacity})"
            )

    # ----- Run and verify -----

    async def run(self) -> Report:
        started = time.monotonic()
        await self.create_actors()
        rider_tasks = [asyncio.create_task(self.run_rider(r)) for r in self.riders]
        try:
            await asyncio.gather(*(self.run_order(n) for n in range(self.cfg.orders)))
            deadline = started + self.cfg.timeout_seconds
            while time.monotonic() < deadline and any(o.open for o in self.orders.values()):
                await asyncio.sleep(0.5)
        finally:
            self.finished.set()
            await asyncio.gather(*rider_tasks)
        await self.verify()
        self.report.duration = time.monotonic() - started
        return self.report

    async def verify(self) -> None:
        """Asks the server for every order's final state."""
        async def check(order: SimOrder) -> None:
            response = await self.call("GET", f"/api/orders/{order.id}", order.customer_token,
                                       "final check")
            if response is None:
                return
            data = response.json()
            if data["status"] == "DELIVERED":
                self.report.delivered += 1
            else:
                self.report.stuck[data["status"]] += 1
            if order.rider_id and data["rider_id"] != order.rider_id:
                self.report.rider_mismatch.append(
                    f"order {order.id}: server says rider {data['rider_id']}, "
                    f"but rider {order.rider_id} accepted it"
                )

        await asyncio.gather(*(check(o) for o in self.orders.values()))


async def simulate(cfg: SimConfig, client: httpx.AsyncClient | None = None) -> Report:
    """Runs one simulation. Pass a client to use your own (e.g. an in-process app)."""
    if client is not None:
        return await Simulation(cfg, client).run()
    # Drop idle connections before uvicorn's 5 s keep-alive timeout does, so a
    # request is never sent on a connection the server is just closing.
    limits = httpx.Limits(max_connections=100, keepalive_expiry=4)
    async with httpx.AsyncClient(base_url=cfg.base_url, timeout=30, limits=limits) as own:
        return await Simulation(cfg, own).run()


# ---------- Command line ----------


def print_summary(cfg: SimConfig, report: Report) -> None:
    def timing(values: list[float]) -> str:
        if not values:
            return "no data"
        return (f"p50 {percentile(values, 50):.1f}s  p95 {percentile(values, 95):.1f}s  "
                f"max {max(values):.1f}s  (n={len(values)})")

    stuck = ", ".join(f"{s} {n}" for s, n in report.stuck.items()) or "none"
    refused = ", ".join(f"{c} {n}" for c, n in report.accept_refused.items()) or "none"
    minutes, seconds = divmod(int(report.duration), 60)

    print(f"\nTomato simulation: {cfg.orders} orders, {cfg.riders} riders "
          f"(capacity {cfg.capacity}), speed x{cfg.speed:g}, took {minutes}m{seconds:02d}s")
    print(f"Orders:    {report.orders_placed} placed, {report.delivered} delivered, stuck: {stuck}")
    print(f"Assign:    READY -> rider accepted   {timing(report.assign_seconds)}")
    print(f"Delivery:  placed -> delivered       {timing(report.delivery_seconds)}")
    print(f"Offers:    {len(report.offers_seen)} seen, {report.offers_accepted} accepted, "
          f"refused: {refused}, foreign ignored: {report.foreign_offers}")
    print(f"Batched:   {report.batched} orders joined a rider's trip to a nearby restaurant")
    print(f"Surge:     {report.surge} orders reached a rider through the surge radius")
    errors = ", ".join(f"{k} x{n}" for k, n in report.errors.most_common()) or "none"
    print(f"Errors:    {errors}")
    print("Checks:")
    for name, passed in report.checks():
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}")
    for problem in (report.two_riders + report.over_capacity + report.rider_mismatch)[:10]:
        print(f"    - {problem}")


def default_webhook_secret() -> str:
    """WEBHOOK_SECRET from the environment, or from a local .env file."""
    if os.environ.get("WEBHOOK_SECRET"):
        return os.environ["WEBHOOK_SECRET"]
    try:
        from dotenv import dotenv_values
    except ImportError:
        return ""
    return dotenv_values(".env").get("WEBHOOK_SECRET") or ""


def parse_args() -> SimConfig:
    d = SimConfig(base_url="", webhook_secret="")
    p = argparse.ArgumentParser(description="Simulate customers, restaurants and moving riders.")
    p.add_argument("--base-url", required=True, help="e.g. http://localhost:8010")
    p.add_argument("--webhook-secret", default=default_webhook_secret(),
                   help="defaults to WEBHOOK_SECRET from the environment or .env")
    p.add_argument("--orders", type=int, default=d.orders)
    p.add_argument("--riders", type=int, default=d.riders)
    p.add_argument("--restaurants", type=int, default=d.restaurants)
    p.add_argument("--customers", type=int, default=d.customers)
    p.add_argument("--near", type=float, nargs=2, default=d.near, metavar=("LAT", "LNG"))
    p.add_argument("--capacity", type=int, default=d.capacity)
    p.add_argument("--rider-area", type=float, default=d.rider_area_meters,
                   help="meters from --near within which riders start and wander "
                        "(e.g. 12000 to have riders beyond the normal 8 km search, for surge)")
    p.add_argument("--speed", type=float, default=d.speed,
                   help="riders move and kitchens cook this many times faster than real life")
    p.add_argument("--ramp", type=float, default=d.ramp_seconds,
                   help="seconds over which orders are placed")
    p.add_argument("--ping-seconds", type=float, default=d.ping_seconds)
    p.add_argument("--poll-seconds", type=float, default=d.poll_seconds)
    p.add_argument("--timeout", type=float, default=d.timeout_seconds,
                   help="give up waiting for deliveries after this many seconds")
    a = p.parse_args()
    if not a.webhook_secret:
        p.error("no webhook secret: pass --webhook-secret or set WEBHOOK_SECRET")
    return SimConfig(
        base_url=a.base_url.rstrip("/"), webhook_secret=a.webhook_secret, orders=a.orders,
        riders=a.riders, restaurants=a.restaurants, customers=a.customers, near=tuple(a.near),
        capacity=a.capacity, rider_area_meters=a.rider_area, speed=a.speed, ramp_seconds=a.ramp,
        ping_seconds=a.ping_seconds,
        poll_seconds=a.poll_seconds, timeout_seconds=a.timeout,
    )


def main() -> None:
    cfg = parse_args()
    report = asyncio.run(simulate(cfg))
    print_summary(cfg, report)
    sys.exit(0 if report.ok else 1)


if __name__ == "__main__":
    main()
