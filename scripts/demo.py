"""
Live demo: a busy delivery run on one screen, with a panel per user.

It registers real accounts (POST /api/auth/register, then POST /api/auth/login)
for restaurants, customers and riders, logs in the admin, gives each restaurant
a menu, and then plays the same run as the simulator: customers order, the
payment provider sends signed webhooks, restaurants accept and cook, riders
ping their location, get offers from dispatch, accept, pick up and deliver.

A page (http://localhost:8020 by default) shows it live:
- a map of restaurants, riders (with a line to their next stop) and drop-offs
- one panel per chosen user, filled by calling the API with *that user's* token:
  customers see their orders and their live tracking stream (ETA), restaurants
  their orders, riders their trips, the admin every order's status and late orders
- a log of who did what, so the hand-offs between users are easy to follow

The page only displays; every action goes through the public API.

Run everything with .\\start.ps1, or against a server that is already running:
    uv run python -m scripts.demo --base-url http://localhost:8010
"""

import argparse
import asyncio
import json
import os
import random
import time
import uuid
import webbrowser
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from scripts.simulate import (
    SimConfig,
    SimRider,
    Simulation,
    error_code,
    point_near,
    print_summary,
)

PAGE = Path(__file__).with_name("demo.html")
PASSWORD = "demo-password-123"
RESTAURANT_NAMES = ["Biryani House", "Roll Corner", "Dosa Point", "Momo Hut", "Pizza Adda",
                    "Thali Ghar", "Chai Stop", "Kebab Lane"]
CUSTOMER_NAMES = ["Asha", "Rahul", "Priya", "Arjun", "Meera", "Kabir", "Isha", "Vikram",
                  "Neha", "Rohan"]
RIDER_NAMES = ["Ravi", "Sunil", "Amit", "Deepak", "Manoj", "Farhan", "Joseph", "Karan",
               "Imran", "Sanjay"]
MENU = [("Chicken Biryani", 250), ("Paneer Roll", 120), ("Mango Lassi", 60)]
FINAL = {"DELIVERED", "CANCELLED"}
REFRESH_SECONDS = 2  # how often the panels ask the API for their user's view


@dataclass
class Actor:
    id: str
    role: str
    name: str
    token: str


def setting(name: str) -> str:
    """A setting from the environment, or from the local .env file."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        from dotenv import dotenv_values
    except ImportError:
        return ""
    return dotenv_values(".env").get(name) or ""


def nth_name(names: list[str], i: int) -> str:
    return names[i % len(names)] + (f" {i // len(names) + 1}" if i >= len(names) else "")


class Demo(Simulation):
    """The simulator, with registered users, a log of every hand-off and per-user views."""

    def __init__(self, cfg: SimConfig, client: httpx.AsyncClient, admin_email: str,
                 admin_password: str, panels: dict[str, int]):
        super().__init__(cfg, client)
        self.admin_login = (admin_email, admin_password)
        self.panel_counts = panels
        self.tag = uuid.uuid4().hex[:6]  # keeps this run's emails unique
        self.started = time.monotonic()
        self.phase = "Registering users"
        self.actors: dict[str, Actor] = {}
        self.by_token: dict[str, Actor] = {}
        self.admin: Actor | None = None
        self.panel_actors: list[Actor] = []
        self.numbers: dict[str, int] = {}  # order id -> the #n shown on screen
        self.order_restaurant: dict[str, str] = {}
        self.offer_orders: dict[str, str] = {}  # offer id -> order id
        self.views: dict[tuple[str, str], dict] = {}  # (user id, order id) -> what they see
        self.live: dict[str, dict] = {}  # order id -> latest tracking event (customer panels)
        self.tracked: set[str] = set()
        self.admin_view: dict = {"board": {}, "late": []}
        self.log: deque = deque(maxlen=300)
        self.ticks = 0

    # ----- Log -----

    def say(self, text: str, who: list[str | None] = (), role: str = "system") -> None:
        self.log.append({"t": round(time.monotonic() - self.started, 1), "text": text,
                         "role": role, "who": [w for w in who if w]})

    def name(self, user_id: str | None) -> str:
        return self.actors[user_id].name if user_id in self.actors else "?"

    def involved(self, order_id: str) -> list[str | None]:
        order = self.orders.get(order_id)
        customer = self.by_token[order.customer_token].id if order else None
        return [customer, self.order_restaurant.get(order_id), order.rider_id if order else None]

    # ----- Setup: real registration and login -----

    async def auth_call(self, path: str, body: dict) -> httpx.Response:
        while True:
            response = await self.client.post(path, json=body)
            if response.status_code != 429:
                return response
            wait = int(response.headers.get("Retry-After", "5"))
            self.say(f"Rate limited on {path}: waiting {wait} s "
                     "(start.ps1 raises RATE_LIMIT_AUTH_PER_MINUTE to avoid this)")
            await asyncio.sleep(wait)

    async def register(self, role: str, name: str, **extra) -> Actor:
        email = f"{name.lower().replace(' ', '.')}.{self.tag}@example.com"
        body = {"role": role, "email": email, "password": PASSWORD, "name": name, **extra}
        response = await self.auth_call("/api/auth/register", body)
        if response.status_code != 201:
            raise SystemExit(f"Registering {name} failed: {response.status_code} {response.text}")
        user_id = response.json()["user"]["id"]
        response = await self.auth_call("/api/auth/login", {"email": email, "password": PASSWORD})
        if response.status_code != 200:
            raise SystemExit(f"Logging in {name} failed: {response.status_code} {response.text}")
        actor = Actor(user_id, role, name, response.json()["access_token"])
        self.actors[actor.id] = actor
        self.by_token[actor.token] = actor
        self.say(f"{name} registered as a {role} and logged in", [actor.id], role)
        return actor

    async def create_actors(self) -> None:
        cfg = self.cfg
        # Password hashing is memory-hungry on the server, so register a few at a time.
        gate = asyncio.Semaphore(4)

        async def one(role: str, name: str, **extra) -> Actor:
            async with gate:
                return await self.register(role, name, **extra)

        spots = [point_near(cfg.near, cfg.rider_area_meters * 0.75) for _ in range(cfg.restaurants)]
        restaurants = await asyncio.gather(*(
            one("restaurant", nth_name(RESTAURANT_NAMES, i), address=f"{i + 1} Demo Street",
                lat=lat, lng=lng) for i, (lat, lng) in enumerate(spots)))
        customers = await asyncio.gather(*(
            one("customer", nth_name(CUSTOMER_NAMES, i),
                phone=f"+9198{random.randint(0, 10**8 - 1):08d}")
            for i in range(cfg.customers)))
        riders = await asyncio.gather(*(
            one("rider", nth_name(RIDER_NAMES, i), capacity=cfg.capacity)
            for i in range(cfg.riders)))

        self.phase = "Writing menus"
        for restaurant, (lat, lng) in zip(restaurants, spots, strict=True):
            menu = []
            for dish, price in MENU:
                response = await self.client.post(
                    "/api/restaurants/me/menu", json={"name": dish, "price": price},
                    headers={"Authorization": f"Bearer {restaurant.token}"})
                if response.status_code != 201:
                    raise SystemExit(f"Menu for {restaurant.name} failed: {response.text}")
                menu.append(response.json())
            self.restaurants.append({"id": restaurant.id, "token": restaurant.token,
                                     "lat": lat, "lng": lng, "menu": menu})
            self.say(f"{restaurant.name} added {len(menu)} dishes to its menu",
                     [restaurant.id], "restaurant")

        self.customers = [{"id": c.id, "token": c.token} for c in customers]
        self.riders = [SimRider(r.id, r.token, cfg.capacity,
                                point_near(cfg.near, cfg.rider_area_meters)) for r in riders]

        email, password = self.admin_login
        response = await self.auth_call("/api/auth/login", {"email": email, "password": password})
        if response.status_code == 200:
            self.admin = Actor(response.json()["user"]["id"], "admin", "Admin",
                               response.json()["access_token"])
            self.say("Admin logged in", [self.admin.id], "admin")
        else:
            self.say(f"Admin login failed ({response.status_code}); "
                     "check ADMIN_EMAIL/ADMIN_PASSWORD")

        counts = self.panel_counts
        self.panel_actors = (list(customers[:counts["customers"]])
                             + list(restaurants[:counts["restaurants"]])
                             + list(riders[:counts["riders"]])
                             + ([self.admin] if self.admin else []))
        self.phase = "Running"

    # ----- Every API call the simulation makes is described in the log -----

    async def call(self, method: str, path: str, token: str | None, label: str,
                   ok: tuple[int, ...] = (200, 201), **kwargs) -> httpx.Response | None:
        body, content = kwargs.get("json"), kwargs.get("content")
        response = await super().call(method, path, token, label, ok, **kwargs)
        if response is not None:
            self.describe(label, path, token, body, content, response)
        return response

    def describe(self, label: str, path: str, token: str | None, body: dict | None,
                 content: bytes | None, response: httpx.Response) -> None:
        actor = self.by_token.get(token) if token else None
        if label == "place order":
            order = response.json()
            self.numbers[order["id"]] = n = len(self.numbers) + 1
            self.order_restaurant[order["id"]] = order["restaurant_id"]
            self.say(f"{actor.name} placed order #{n} at {self.name(order['restaurant_id'])} "
                     f"(Rs {order['total']})", [actor.id, order["restaurant_id"]], "customer")
        elif label == "payment webhook":
            order_id = json.loads(content)["data"]["order_id"]
            self.say(f"Payment provider: order #{self.numbers[order_id]} paid (signed webhook)",
                     self.involved(order_id), "payment")
        elif label.startswith("status "):
            order_id, status = path.split("/")[3], body["status"]
            n = self.numbers.get(order_id, "?")
            text = {"ACCEPTED": f"accepted order #{n} and started cooking",
                    "READY": f"marked order #{n} READY: dispatch looks for a rider",
                    "PICKED_UP": f"picked up order #{n}",
                    "DELIVERED": f"delivered order #{n}"}[status]
            self.say(f"{actor.name} {text}", self.involved(order_id), actor.role)
        elif label == "offers":
            for offer in response.json()["offers"]:
                if offer["offer_id"] in self.offer_orders or offer["order_id"] not in self.numbers:
                    continue
                self.offer_orders[offer["offer_id"]] = offer["order_id"]
                extra = ""
                batch_with = offer.get("batch_with_order_id")
                if batch_with in self.numbers:
                    extra += f", on the way to #{self.numbers[batch_with]} (batch)"
                if offer.get("surge"):
                    extra += " (surge: few riders nearby)"
                self.say(f"Dispatch offered order #{self.numbers[offer['order_id']]} to "
                         f"{actor.name}, {offer['distance_meters'] / 1000:.1f} km away{extra}",
                         [*self.involved(offer["order_id"]), actor.id], "dispatch")
        elif label == "accept":
            order_id = self.offer_orders.get(path.split("/")[5], "")
            n = self.numbers.get(order_id, "?")
            if response.status_code == 200:
                self.say(f"{actor.name} accepted order #{n}",
                         [*self.involved(order_id), actor.id], "rider")
            else:
                self.say(f"{actor.name} was too late for order #{n} ({error_code(response)})",
                         [actor.id], "rider")

    # ----- Panels: each user's view, fetched with their own token -----

    def orders_of(self, actor: Actor) -> list[str]:
        if actor.role == "customer":
            return [o.id for o in self.orders.values() if o.customer_token == actor.token]
        if actor.role == "restaurant":
            return [oid for oid, rid in self.order_restaurant.items() if rid == actor.id]
        if actor.role == "rider":
            return [o.id for o in self.orders.values() if o.rider_id == actor.id]
        return list(self.orders)

    async def fetch(self, actor: Actor, path: str) -> dict | None:
        try:
            response = await self.client.get(
                path, headers={"Authorization": f"Bearer {actor.token}"})
        except httpx.HTTPError:
            return None
        return response.json() if response.status_code == 200 else None

    async def refresh(self, actor: Actor) -> None:
        async def one(order_id: str) -> None:
            seen = self.views.get((actor.id, order_id))
            if seen and seen["status"] in FINAL:
                return
            data = await self.fetch(actor, f"/api/orders/{order_id}")
            if data:
                self.views[(actor.id, order_id)] = data

        await asyncio.gather(*(one(oid) for oid in self.orders_of(actor)))
        if actor.role == "customer":
            for order_id in self.orders_of(actor):
                if order_id not in self.tracked:
                    self.tracked.add(order_id)
                    asyncio.create_task(self.track(actor, order_id))

    async def refresh_admin(self) -> None:
        if not self.admin:
            return
        await self.refresh(self.admin)
        late = await self.fetch(self.admin, "/api/admin/delays?limit=100")
        if late is not None:
            # The admin sees every late order; earlier runs' leftovers are only counted.
            self.admin_view["late"] = [o for o in late["orders"] if o["order_id"] in self.numbers]
            self.admin_view["late_elsewhere"] = late["count"] - len(self.admin_view["late"])

    async def track(self, actor: Actor, order_id: str) -> None:
        """The customer's live tracking stream (SSE), as their app would open it."""
        headers = {"Authorization": f"Bearer {actor.token}"}
        try:
            async with self.client.stream("GET", f"/api/orders/{order_id}/track", headers=headers,
                                          timeout=httpx.Timeout(10, read=None)) as response:
                event = None
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        self.live[order_id] = {"event": event, "at": time.monotonic(),
                                               **json.loads(line.split(":", 1)[1])}
        except httpx.HTTPError:
            pass

    async def watch(self) -> None:
        while True:
            self.ticks += 1
            jobs = [self.refresh(a) for a in self.panel_actors if a.role != "admin"]
            if self.ticks % 3 == 0:  # the admin sees every order: ask less often
                jobs.append(self.refresh_admin())
            await asyncio.gather(*jobs, return_exceptions=True)
            await asyncio.sleep(REFRESH_SECONDS)

    # ----- Playing it -----

    async def play(self) -> None:
        watcher = asyncio.create_task(self.watch())
        try:
            report = await self.run()
        except SystemExit as exc:
            self.phase = f"Setup failed: {exc}"
            self.say(self.phase)
            return
        self.phase = "Finished"
        passed = sum(ok for _, ok in report.checks())
        self.say(f"Run finished: {report.delivered} of {report.orders_placed} delivered, "
                 f"{passed} of {len(report.checks())} checks passed")
        print_summary(self.cfg, report)
        await asyncio.sleep(REFRESH_SECONDS * 3)  # one more admin refresh for the final board
        watcher.cancel()

    # ----- What the page shows -----

    def panel(self, actor: Actor) -> dict:
        items = []
        for order_id in sorted(self.orders_of(actor), key=lambda oid: -self.numbers.get(oid, 0)):
            view = self.views.get((actor.id, order_id))
            if not view:
                continue
            rider = self.name(view["rider_id"]) if view["rider_id"] else None
            if actor.role == "customer":
                detail = f"from {self.name(view['restaurant_id'])}, " + (
                    f"rider {rider}" if rider else "no rider yet")
                live = self.live.get(order_id)
                if live and view["status"] not in FINAL and live.get("eta_seconds") is not None:
                    detail += f"; live ETA {live['eta_seconds'] / 60:.1f} min"
            elif actor.role == "restaurant":
                customer = self.by_token[self.orders[order_id].customer_token].name
                detail = f"for {customer}, " + (f"rider {rider}" if rider else "no rider yet")
            else:
                detail = f"{self.name(view['restaurant_id'])} to " \
                         f"{self.by_token[self.orders[order_id].customer_token].name}"
            items.append({"title": f"Order #{self.numbers.get(order_id, '?')}",
                          "badge": view["status"], "detail": detail})

        note = ""
        if actor.role == "rider":
            sim = next(r for r in self.riders if r.id == actor.id)
            note = f"carrying {len(sim.jobs)} of {sim.capacity}; pings every 5 s"
        elif actor.role == "customer":
            note = "tracking live (SSE)"
        elif actor.role == "admin":
            board = Counter(v["status"] for (uid, _), v in self.views.items() if uid == actor.id)
            note = ", ".join(f"{s} {c}" for s, c in sorted(board.items())) or "no orders yet"
            if self.admin_view.get("late_elsewhere"):
                note += f" (+{self.admin_view['late_elsewhere']} late orders from earlier runs)"
            items = [{"title": f"Order #{self.numbers.get(o['order_id'], '?')}",
                      "badge": o["reason"], "detail": f"{o['stage']}, "
                      f"{o['minutes_in_stage']:.0f} of {o['limit_minutes']:.0f} min"}
                     for o in self.admin_view["late"]] or [
                {"title": "Late orders", "badge": "none", "detail": "every order is on time"}]

        recent = [e for e in self.log if actor.id in e["who"]][-4:]
        return {"role": actor.role, "name": actor.name, "note": note, "items": items[:6],
                "recent": recent[::-1]}

    def state(self) -> dict:
        orders = list(self.orders.values())
        report = self.report
        stats = {
            "placed": report.orders_placed,
            "delivered": sum(o.delivered_at is not None for o in orders),
            "waiting for rider": sum(o.ready_at is not None and o.rider_id is None
                                     and o.open for o in orders),
            "on the road": sum(o.rider_id is not None and o.open for o in orders),
            "batched": report.batched,
            "surge": report.surge,
            "errors": sum(report.errors.values()),
        }
        panel_ids = {a.id for a in self.panel_actors}
        riders = []
        for r in self.riders:
            stops = [j.dropoff if j.picked_up else j.pickup for j in r.jobs]
            riders.append({"name": self.name(r.id), "lat": r.position[0], "lng": r.position[1],
                           "load": len(r.jobs), "panel": r.id in panel_ids,
                           "to": min(stops, key=lambda s: abs(s[0] - r.position[0])
                                     + abs(s[1] - r.position[1])) if stops else None})
        return {
            "phase": self.phase,
            "elapsed": round(time.monotonic() - self.started),
            "stats": stats,
            "checks": [{"name": n, "ok": ok} for n, ok in report.checks()]
            if self.phase == "Finished" else [],
            "map": {
                "restaurants": [{"name": self.name(r["id"]), "lat": r["lat"], "lng": r["lng"]}
                                for r in self.restaurants],
                "riders": riders,
                "drops": [{"n": self.numbers.get(o.id), "lat": o.dropoff[0], "lng": o.dropoff[1],
                           "assigned": o.rider_id is not None} for o in orders if o.open],
            },
            "panels": [self.panel(a) for a in self.panel_actors],
            "log": list(self.log)[-80:][::-1],
        }


def page_app(demo: Demo) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return PAGE.read_text(encoding="utf-8")

    @app.get("/state")
    async def state() -> dict:
        return demo.state()

    return app


async def run(cfg: SimConfig, port: int, open_browser: bool, panels: dict[str, int]) -> None:
    limits = httpx.Limits(max_connections=200, keepalive_expiry=4)
    async with httpx.AsyncClient(base_url=cfg.base_url, timeout=30, limits=limits) as client:
        demo = Demo(cfg, client, setting("ADMIN_EMAIL"), setting("ADMIN_PASSWORD"), panels)
        server = uvicorn.Server(uvicorn.Config(page_app(demo), host="127.0.0.1", port=port,
                                               log_level="warning"))
        serving = asyncio.create_task(server.serve())
        while not server.started and not serving.done():
            await asyncio.sleep(0.1)
        if serving.done():
            raise SystemExit(f"Couldn't start the demo page on port {port} (in use?)")
        url = f"http://localhost:{port}"
        print(f"Demo page: {url}  (Ctrl+C to stop)")
        if open_browser:
            webbrowser.open(url)
        playing = asyncio.create_task(demo.play())
        await serving  # until Ctrl+C
        playing.cancel()


def main() -> None:
    p = argparse.ArgumentParser(description="Busy delivery run with a live per-user view.")
    p.add_argument("--base-url", default="http://localhost:8010")
    p.add_argument("--port", type=int, default=8020, help="port for the demo page")
    p.add_argument("--orders", type=int, default=20)
    p.add_argument("--riders", type=int, default=10)
    p.add_argument("--restaurants", type=int, default=4)
    p.add_argument("--customers", type=int, default=8)
    p.add_argument("--speed", type=float, default=8,
                   help="riders move and kitchens cook this many times faster than real life")
    p.add_argument("--no-browser", action="store_true", help="don't open the page")
    a = p.parse_args()
    secret = setting("WEBHOOK_SECRET")
    if not secret:
        p.error("no WEBHOOK_SECRET in the environment or .env")
    cfg = SimConfig(base_url=a.base_url.rstrip("/"), webhook_secret=secret, orders=a.orders,
                    riders=a.riders, restaurants=a.restaurants, customers=a.customers,
                    speed=a.speed, ramp_seconds=45)
    panels = {"customers": 2, "restaurants": 2, "riders": 3}
    try:
        asyncio.run(run(cfg, a.port, not a.no_browser, panels))
    except KeyboardInterrupt:
        pass
    print("Demo stopped.")


if __name__ == "__main__":
    main()
