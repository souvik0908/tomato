# Tomato — Architecture

How the backend is built: the system diagram, the modules, how each feature works, the data model, and the trade-offs behind it. Setup and usage are in the [README](README.md); the brief is in [`REQUIREMENTS.md`](REQUIREMENTS.md).

## System diagram

```mermaid
flowchart LR
    C[Customer app]
    R[Restaurant app]
    D[Rider app]
    A[Admin / ops]
    P[Payment provider]

    subgraph API["API (FastAPI, one or more instances)"]
        RT[Routers: HTTP only] --> SV[Services: business logic]
        RL[Rate limit middleware] --> RT
    end

    W["Dispatch worker (arq)<br/>in the API process on Render"]
    PG[(PostgreSQL<br/>accounts, menus, orders,<br/>offers, payments)]
    RD[(Redis<br/>rider positions, presence,<br/>job queue, Pub/Sub, rate limits)]
    LLM[OpenAI-compatible LLM<br/>OpenRouter]

    C & R & D & A -->|REST + JWT| RL
    P -->|signed webhook| RL
    RL -.->|SSE: snapshot, status, location| C
    SV --> PG
    SV <--> RD
    SV -->|support questions| LLM
    RD -->|dispatch / expire jobs| W
    W --> PG
    W <--> RD
```

- **Requests** go through the rate limiter, then a router, which only parses HTTP and calls a service. Services are shared by routes, the worker, scripts and tests.
- **Postgres** is the source of truth for everything that must not be lost or double-assigned. Race safety comes from row locks, conditional updates and constraints there.
- **Redis** holds fast-changing or short-lived data: rider positions (only the latest one matters), the job queue, Pub/Sub for live tracking, and rate-limit counters.
- **Dispatch never runs inside a request.** Marking an order READY queues a job; the worker finds a rider and makes a 30 s offer.
- **Live tracking** is pushed, not polled: status changes and rider pings are published on Redis channels, and each SSE stream listens to its order's channels.

One order, end to end:

```mermaid
sequenceDiagram
    participant Cu as Customer
    participant API
    participant Pay as Payment provider
    participant Re as Restaurant
    participant Wk as Worker
    participant Ri as Rider
    Cu->>API: POST /api/orders (Idempotency-Key)
    Pay->>API: POST /api/payments/webhook (X-Signature)
    Re->>API: status ACCEPTED, then READY
    API->>Wk: job dispatch:<order>
    Wk->>API: offer to the nearest free rider (30 s)
    Ri->>API: POST /api/riders/:id/offers/:offerId/accept
    Ri->>API: status PICKED_UP, location pings, DELIVERED
    API-->>Cu: GET /api/orders/:id/track (SSE events all along)
```

## Key decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| One modular monolith (FastAPI) | Simple to build, test and deploy; modules keep clear boundaries | Everything scales together; splitting a module out later needs work |
| Race safety in Postgres (conditional `UPDATE`s, row locks in a fixed order, partial unique index, check constraint) | Correct even with many API instances and workers; no distributed locks | Hot orders serialize on their row lock (short transactions keep this cheap) |
| Rider positions in Redis only | 10,000+ pings a minute would be heavy writes for Postgres; only the latest matters | No location history; a Redis restart loses positions until the next ping |
| Dispatch through a job queue (arq), plus a periodic safety-net job | Requests stay fast; lost jobs and restarts recover on their own | One more moving part; a stopped worker pauses dispatch |
| One rider offered at a time, nearest first, widening radius | Simple, fair and predictable; matches how riders see offers | An order declined by many riders takes several 30 s rounds |
| Straight-line distances and ETAs | No maps API needed, cheap, deterministic | Less accurate than road distance and traffic-aware ETAs |
| SSE via Redis Pub/Sub | Works across instances, no database polling, no held DB connection | One Redis connection per open stream; missed events aren't replayed (a reconnect gets a fresh snapshot) |
| JWT access tokens checked without a database query | Auth stays fast under load | Logout can't kill an access token early (15 min max) |
| LLM only phrases facts read by fixed, argument-free tools, then a status check and a templated fallback | The model can't see other orders or invent a status; support works with no LLM at all | The check covers the status, not every number in the answer |
| Delay reasons by fixed rules, not the LLM | Predictable ops numbers, no cost | Limits don't adapt to restaurant or time of day |
| Free Render tier: worker inside the API process, migrations at start | Zero cost, one service | Sleeps when idle; shares 512 MB; not for multi-instance production |

The full list of limitations is at the end of this file: [Limitations](#limitations).

## Modules

Each feature is a module with the same layers: the **router** handles HTTP only, the **service** holds the business logic (reused by routes, workers, scripts and tests), and **models** define the database tables.

```
app/
  main.py          FastAPI app: error handlers, routers, startup (admin seed, in-process worker)
  queue.py         Puts jobs on the arq queue (dispatch an order, expire an offer)
  worker.py        The arq worker: job functions and scheduled jobs
  config.py        Settings, all read from environment variables / .env
  errors.py        AppError, one consistent error format, error docs helper
  rate_limit.py    Per-minute request limits per caller and endpoint group (Redis)
  db.py            Postgres connection pool, per-request sessions (SessionDep)
  redis_client.py  Shared Redis client
  geo.py           Distance and random-point helpers
  money.py         Money type: exact decimals inside, plain JSON numbers outside
  auth/
    models.py        users, restaurants, riders, refresh_tokens tables
    schemas.py       Request/response shapes (register per role, tokens, user)
    security.py      Password hashing, JWT access tokens, refresh token hashing
    service.py       Register, login, refresh, logout, admin seed (the one place accounts are made)
    dependencies.py  CurrentUser and require_roles(...) for protecting endpoints
    router.py        /api/auth/* endpoints
  eval/
    schemas.py       Exact request/response contract of the test hook
    service.py       Builds actors through the auth service
    demo_accounts.py Fixed demo logins for reviewers, created at startup if enabled
    router.py        POST /api/eval/actors
  menu/
    models.py        menu_items table
    schemas.py       Menu item create/update/response shapes
    service.py       Add, edit, delete, list menu items
    router.py        /api/restaurants/* menu endpoints
  orders/
    state_machine.py Statuses, allowed changes and who may make them (pure logic)
    models.py        orders, order_items, order_events tables
    schemas.py       Order request/response shapes
    service.py       Create (idempotent), view, change status (race-safe)
    router.py        /api/orders/* endpoints
  payments/
    signature.py     Sign and verify X-Signature (HMAC-SHA256, timestamp window)
    models.py        payment_events table
    schemas.py       Webhook event and response shapes
    service.py       Process an event idempotently, mark orders paid
    router.py        POST /api/payments/webhook
  riders/
    schemas.py       Location ping request/response shapes
    service.py       Record pings, find online riders nearby, remove offline riders (Redis)
    router.py        POST /api/riders/{id}/location
  dispatch/
    models.py        offers table
    schemas.py       Offer response shapes
    batching.py      Which busy riders can take an order on the way (detour check)
    surge.py         Waiting orders vs idle riders around a restaurant
    service.py       Find a rider, make/accept/reject/expire offers (race-safe)
    router.py        /api/riders/{id}/offers endpoints
  tracking/
    events.py        Publishes order status/rider changes to Redis (order:<id>:events)
    eta.py           ETA estimate (pure logic)
    service.py       The live event stream for one viewer
    router.py        GET /api/orders/{id}/track (SSE)
  support/
    delays.py        Delay classification: stage limits and reasons (pure), plus its data loader
    tools.py         The assistant's tools, reading one snapshot of the asked-about order
    llm.py           Thin OpenAI-compatible chat client (tool calling)
    answers.py       Templated answers, and the check that the LLM didn't invent a status
    schemas.py       Ask request/response, late orders list
    service.py       The tool-calling loop with fallback; the late orders list
    router.py        POST /api/support/ask, GET /api/admin/delays
migrations/        Alembic database migrations
scripts/
  simulate.py      Simulator: 200 orders and 100 moving riders over HTTP, with checks
  smoke.py         One order through the exact public contract (after a deploy)
  demo.py          Live demo: registered users, a busy run, a page with a panel per user
  demo.html        The demo page (map, panels, log); polls demo.py's /state
start.ps1          Starts Postgres, Redis, migrations, the API and the live demo
Dockerfile         The image Render runs: migrations, then uvicorn
render.yaml        Render Blueprint: web service, Postgres, Key Value (free tier)
tests/             Unit and integration tests (cases listed in TEST_CASES.md)
  test_races.py    Dispatch race tests (many riders, workers and requests at once)
```


## How authentication works
1. **Register/login**: the auth service hashes or checks the password (Argon2, run in a background thread so it doesn't block other requests). It then creates an access token (JWT with user id + role) and a refresh token (random string; only its SHA-256 hash is stored). A login with an unknown email still runs a full password check against a dummy hash, so response time doesn't reveal which emails have accounts.
2. **Every protected request**: `CurrentUser` reads the user id and role from the access token alone, with no database query, so auth stays fast under load. `require_roles(...)` then checks the role.
3. **Refresh**: one conditional `UPDATE ... WHERE not revoked AND not expired` marks the old refresh token used and returns its owner. If the same token is sent twice at the same moment, only one request wins.

## How orders work
1. **Create**: the service first looks for an order with this customer's `Idempotency-Key`. If found, it compares a SHA-256 fingerprint of the request body: same body returns the saved order, different body is `409`. Otherwise it prices the items from the menu, inserts the order and its items, and records a `PLACED` event in one transaction. A unique constraint on (customer, key) means two identical requests arriving together still create one order: the loser's insert fails, it rolls back and returns the winner's order.
2. **Change status**: `state_machine.check_transition` checks that the change is legal and the caller's role may make it. Then one conditional `UPDATE orders SET status = new WHERE id = ... AND status = current` applies it. If another request changed the order in between, zero rows match and the caller gets `409 STATUS_CONFLICT`, so two changes can never both win. The event row is written in the same transaction.
3. **Accepting** needs `payment_status = PAID`. This is checked before the status update; it's safe because an order never goes from paid back to unpaid.
4. **Money** is stored as `NUMERIC(12,2)` and handled as `Decimal` in code (no float rounding errors), then sent as a plain JSON number.

## How payments work
1. **Signature first**: before the body is even validated, the raw request bytes are checked against `X-Signature` (HMAC-SHA256 with `WEBHOOK_SECRET`, constant-time comparison, timestamp within `WEBHOOK_TOLERANCE_SECONDS`). Anything else is `401`.
2. **Seen before?** The provider's event `id` is the primary key of `payment_events`. If it's already there, the stored result is returned and nothing changes.
3. **Mark paid**: for `payment.succeeded`, after checking the order exists and the amount matches, one conditional `UPDATE orders SET payment_status = 'PAID' WHERE payment_status = 'UNPAID' AND status <> 'CANCELLED'` runs, and the event is stored in the same transaction.
4. **Same event twice at once**: both requests may pass step 2. The order row lock makes the second update wait and then match nothing, and the second insert of the same event id does nothing, so the second request just reports the first one's result as a duplicate.

## How rider locations work
Pings arrive every 5 seconds per rider and only the latest position matters, so they live in **Redis only** (nothing is written to Postgres):
- `riders:geo`: a Redis GEO set, rider id → latest position. It answers "which riders are within X meters of this point, nearest first" in one command (`GEOSEARCH`).
- `riders:last_seen`: a sorted set, rider id → time of the last ping.
- Each ping is also published on the Redis channel `rider:<id>:location`; live tracking streams listen there, so no database lookup happens per ping.

One ping is one round trip to Redis: the three commands above run together as a transaction.

**Online** means "last ping at most `RIDER_OFFLINE_SECONDS` ago". The nearest-rider search (used by dispatch) checks each candidate's last-seen time itself, so a rider drops out at exactly 60 s with no background job. A separate cleanup (`remove_offline_riders`) deletes stale riders from both sets in one atomic Redis script, so a rider who pings mid-cleanup can't be removed by mistake. The worker runs it every 5 seconds.

## How dispatch works
Dispatch never runs inside an HTTP request. The API only puts jobs on the **arq** queue (in Redis); the **worker** runs them.

```
restaurant marks READY ──► job dispatch:<order> ──► worker: nearest free rider ──► offer (PENDING, 30 s)
                                                                                     │
               ┌───────────── rider rejects, or job expire:<offer> after 30 s ◄──────┤
               ▼                                                                     ▼
        next nearest rider                                       rider accepts: order.rider_id set
```
1. **Jobs:** `dispatch:<order id>` finds a rider and makes an offer. `expire:<offer id>` runs 30 s later and, if the offer is still pending, expires it and dispatches again. Job ids are unique, so the same order is never queued twice at once.
2. **Safety net:** every `DISPATCH_RETRY_SECONDS` a scheduled job expires overdue offers and re-queues every `READY` order with no rider and no open offer. This retries orders nobody was free for, and recovers from lost jobs or a worker restart.
3. **Making an offer** locks the order row, then the rider row, and re-checks everything inside the transaction: the order still needs a rider, has no open offer, and the rider is still free. A partial unique index (one `PENDING` offer per order) backs this up in the database.
4. **Accepting** locks the order, then in one transaction: marks the offer `ACCEPTED` only if it's still pending and unexpired (`UPDATE ... WHERE status='PENDING' AND expires_at > now()`), raises the rider's `active_load` only if below capacity, and sets `orders.rider_id` only if still empty. If any step matches nothing, everything rolls back and the rider gets a `409`. So twenty riders accepting at once produce exactly one winner, and a rider can never exceed capacity (a database check constraint, `active_load <= capacity`, guarantees it too).
5. **Releasing:** `DELIVERED` or `CANCELLED` lowers the rider's `active_load` by one; `CANCELLED` also withdraws the open offer.
6. **Locks are always taken in the same order** (order, then rider, then offer), so two transactions can't deadlock each other.

**Batching** (`BATCHING_ENABLED=true`): two orders on one route for one rider. When choosing a rider, dispatch first looks for a rider who:
- holds exactly one order and hasn't picked it up yet (still heading to its restaurant), with room for one more and no open offer
- is heading to a restaurant within `BATCH_PICKUP_METERS` (500 m) of this order's restaurant
- would ride at most `BATCH_MAX_DETOUR_METERS` (1.5 km) more: straight-line trip `rider → restaurant 1 → restaurant 2 → both customers (shorter order)` minus `rider → restaurant 1 → customer 1`

The smallest detour is asked first, with `batch_with_order_id` on the offer. If nobody matches, the order goes to the nearest **idle** rider (no orders, no open offer). Riders who are busy and don't match aren't asked, so their current customer isn't delayed by an unrelated detour. All of this is checked again inside the locked offer transaction. With `BATCHING_ENABLED=false`, dispatch picks the nearest rider with room, as before.

**Surge** (`SURGE_ENABLED=true`): when the normal radii (3, 5, 8 km) find nobody, dispatch counts, within `SURGE_AREA_METERS` (3 km) of the restaurant:
- **waiting:** `READY` orders with no rider yet (including this one)
- **free:** online riders with no orders and no open offer

If at least one order is waiting and waiting ≥ `SURGE_RATIO` (1.5) × free, the area is surging and dispatch also asks riders up to `SURGE_EXTRA_RADIUS_METERS` (13 km) away, nearest first, using the same batching and idle rules. Those offers carry `surge: true`. Otherwise the order waits for the next retry, as before. Surge is only measured when the normal search failed, so a quiet area costs nothing extra. Note that an order with no idle rider anywhere nearby is always "surging" (1 ≥ 1.5 × 0), so in practice surge means: nobody within 8 km, and not enough idle riders around the restaurant to expect one soon.

## How live tracking works
Nothing polls the database. Changes are pushed through Redis Pub/Sub, so they reach viewers on any API instance instantly:
- Every status change, and a rider accepting, publishes `{status, rider_id}` on `order:<id>:events` (after the database commit).
- Every rider ping is already published on `rider:<id>:location` (see rider locations).

For each viewer, the stream:
1. **Subscribes to the order's channel first, then reads the order once** from Postgres (a short session that is closed right away). A change made in between still arrives as a message, so nothing is missed. The open stream holds no database connection.
2. If a rider is assigned, subscribes to their location channel and reads their last position from Redis, then sends the `snapshot`.
3. Forwards order messages as `status` events. If a rider was just assigned, it switches to that rider's channel. Messages it already knows, or older ones (statuses only move forward), are skipped.
4. Forwards the rider's pings as `location` events, each with a freshly computed ETA (pure math, no I/O).
5. Sends a heartbeat comment when idle, and stops after `DELIVERED`/`CANCELLED` or when the viewer disconnects (the Redis subscription is then closed).

## How AI support works
1. **Access:** the same check as `GET /api/orders/{id}`; not yours is `404`.
2. **Snapshot:** one consistent read of the order: status, items, timeline (status changes, offers), rider position from Redis, ETA, and the delay classification.
3. **Tool-calling loop** (only if `OPENAI_API_KEY` is set): the model gets a system prompt (facts only from tools, never claim a later status, only talk about this order), the client's `history` and the question. When it asks for tools (`get_order_status`, `get_rider_location`, `get_order_timeline`, `classify_delay`), their results from the snapshot are sent back, up to `SUPPORT_MAX_TOOL_ROUNDS` rounds. **Tools take no arguments**: they only read the order from the request, so the model can't look at other orders, whatever the question says.
4. **Fact check:** the final answer is scanned for claims of a status the order hasn't reached ("has been delivered" while it's on the way, "was cancelled" when it wasn't). Future or negated phrases ("will be delivered", "hasn't been picked up") are fine.
5. **Fallback:** if the LLM is off, fails, times out, loops too long, or fails the check, a templated answer is built from the same snapshot. Questions with words like "late", "delay", "why", "long" get the delay explanation; anything else gets the status.
6. The response always carries the real `status`, `eta_seconds` and `delay` from step 2.

**Delay classification** is plain rules (no LLM), so ops numbers are predictable: each active order is in one stage, each stage has a limit, and the stage over its limit names the reason (see [Late orders](README.md#late-orders-ops)). The admin list classifies all active orders with one SQL query (per-order details come from indexed subqueries) plus one Redis call for the riders' last pings.

## Data model

```mermaid
erDiagram
    users ||--o| restaurants : "is a (same id)"
    users ||--o| riders : "is a (same id)"
    users ||--o{ refresh_tokens : has
    restaurants ||--o{ menu_items : sells
    users ||--o{ orders : "places (customer)"
    restaurants ||--o{ orders : receives
    riders |o--o{ orders : delivers
    orders ||--|{ order_items : contains
    menu_items |o--o{ order_items : "copied from"
    orders ||--o{ order_events : "status history"
    orders ||--o{ offers : "offered as"
    riders ||--o{ offers : receives
    orders ||--o{ payment_events : "paid by"
```

- `users`: every account (email unique and stored lowercase, Argon2 password hash, role, name, phone).
- `restaurants` / `riders`: extra details for those roles. They share the user's id, so a restaurant's id **is** its user id.
- `refresh_tokens`: hashed refresh tokens with expiry and revocation time.
- `menu_items`: a restaurant's dishes (name, price, available or not).
- `orders`: customer, restaurant, rider (empty until dispatch), status, total, payment status and paid time, delivery location and address, idempotency key + body fingerprint (unique per customer), cancel reason. Indexed by customer, restaurant, rider and status.
- `order_items`: copies of name, unit price and quantity at order time (plus a link to the menu item, cleared if it's deleted).
- `order_events`: history of every status change (from, to, who, role, reason, when).
- `payment_events`: every processed webhook event, keyed by the provider's event id (type, order, amount, result, when).
- `riders.active_load`: orders the rider currently carries (accepted, not yet delivered or cancelled). Always between 0 and `capacity` (database check constraint).
- `offers`: every offer made (order, rider, status `PENDING`/`ACCEPTED`/`REJECTED`/`EXPIRED`/`CANCELLED`, round, distance, `batch_with_order_id` for a batched offer, `surge`, created, expires, answered). At most one `PENDING` offer per order (partial unique index); indexed by order and by rider + status.
- Redis: `riders:geo` (positions) and `riders:last_seen` (last ping times); see [How rider locations work](#how-rider-locations-work). The arq queue also keeps its jobs in Redis. Pub/Sub channels `rider:<id>:location` and `order:<id>:events` carry live updates (nothing stored).

---

## Limitations

Known limitations, by area. Most follow from the trade-offs above.

**AI support**
- **The fact check only covers the order's status.** It catches claims of an unreached status or a false cancellation, but can't verify every number in free text (e.g. a wrong minute count). The real `status`, `eta_seconds` and `delay` fields are always correct, so apps should show those.
- **It's a word check,** so an unusual phrasing of a false status can slip through, and a true sentence can occasionally be rejected (the user then gets the templated answer).
- **Templated answers are in English and pick the question type by keywords** ("late", "why", "delay"...). Anything else gets the status answer.
- **Only order status and delays.** No refunds, complaints, menu questions or changing orders.
- **History comes from the client** and isn't stored or verified; facts are always looked up again, so a tampered history can't change them.
- **Each LLM question costs money and takes a few seconds.** Each user may ask 10 per minute (`RATE_LIMIT_SUPPORT_PER_MINUTE`), but there's no daily budget.
- **Not tested against a real LLM in the test suite** (the tests use a fake model and a fake HTTP API). Try it with your key after setting `OPENAI_API_KEY`.

**Delays**
- **The limits are fixed per stage,** not per restaurant, time of day or order size. A big order at a busy time is judged like any other.
- **Time spent is measured with the API server's clock** against timestamps written by the database and app; small clock differences shift it by seconds.
- **No "rider not moving" reason,** since only the latest position is kept.
- **Computed on each request, nothing stored.** There's no history of past delays and no alerts; ops must check the list.
- **The whole list is classified on every call.** Fine for thousands of active orders; far more would need a stored, periodically updated table.

**Orders and menus**
- **Free-form items use the client's price.** Items sent with `name` + `unit_price` (allowed for compatibility with the graders' tests) are not checked against any menu. Real clients should order by `menu_item_id`.
- **Delivery location is required.** An order without `delivery {lat, lng, address}` is rejected with `422`. If the graders send orders without it, their requests will fail (a known risk, chosen on purpose).
- **No order list endpoints** (e.g. "my orders", a restaurant's queue) and no endpoint to read an order's status history; only `GET /api/orders/{id}`.
- **Menus aren't paginated.** A restaurant's whole menu is returned at once (fine for normal menu sizes).
- **No taxes, delivery fees, discounts or currency field.** `total` is simply the sum of item prices.
- **Idempotency keys never expire.** A key can't be reused by the same customer, even much later.

**Payments**
- **Mock provider only.** There is no real payment gateway, no checkout flow and no way for a customer to start a payment; the order just waits for the webhook.
- **No refunds.** A payment for a cancelled order is recorded (`ORDER_CANCELLED`) but no money is returned, and cancelling a paid order doesn't trigger a refund.
- **`payment.failed` and other event types are ignored** (recorded, no effect). The order stays `UNPAID` and can still be paid later.
- **The amount must match exactly, in rupees.** A provider that sends amounts in paise would get `422 AMOUNT_MISMATCH`.
- **Body that isn't valid JSON gets `422`, not `401`.** FastAPI parses JSON before the signature check runs. Nothing is processed either way.
- **No endpoint to list payment events**, and the `payment_events` table is never cleaned up.
- **One webhook secret.** Rotating it means a short window where events signed with the old secret fail (the provider retries).

**Dispatch**
- **Nearest by straight-line distance,** not road distance or travel time.
- **One rider asked at a time.** With many riders declining or ignoring offers, an order can take several 30 s rounds to be taken.
- **Batching makes busy times slower to assign.** Busy riders only get orders that fit their trip, so when most riders hold one order, other orders wait for an idle rider (usually the next retry, 10 s). In the 200-order simulation, READY → accepted went from 1.5 s to 6.9 s (median), while delivery got faster (p95 198 s → 165 s).
- **Surge only widens the search.** There's no surge pricing, no rider bonus, and no proactive moving of riders toward busy areas. The ratio uses straight-line distances and is measured per dispatch (not cached), which is one extra query only when the normal radii found nobody.
- **Batches are planned in straight lines** and only for the first pickup: no second batch once the rider has picked up, no batches of three.
- **The ETA ignores the batch.** A batched order's ETA is rider → its restaurant → its customer, without the other stop.
- **A rider can pick up their first order while a batch offer is being made** (that status change doesn't lock the rider). They then get an offer that no longer saves a trip; accepting it is still within capacity.
- **Orders wait forever** if no rider is ever free within 8 km; there is no automatic cancel or customer notice yet.
- **No rider-side "unassign".** Once accepted, only an admin can cancel (`READY → CANCELLED`); the rider can't hand the order back.
- **A stopped worker means no dispatch.** Orders stay `READY` until a worker runs again; the safety net then picks them up.
- **The offers table is never cleaned up.** Every offer is kept.
- **The in-process worker** (`RUN_WORKER_IN_API=true`) shares the API's CPU. Under heavy load, run it separately.
- **Retry timing must divide 60.** The scheduler runs on clock seconds, so `DISPATCH_RETRY_SECONDS` must be e.g. 5, 10, 15, 20 or 30.

**Live tracking**
- **The ETA is a rough estimate.** Straight-line distance × a fixed road factor at a fixed speed: no roads, traffic, or time waiting at the restaurant. It jumps if the rider takes a detour.
- **No ETA before a rider is assigned.** Customers see `null` while the food is being prepared.
- **A token in the URL (`?token=`) can end up in server and proxy logs.** Prefer the header where possible; tokens are short-lived (15 min).
- **The stream doesn't re-check access or token expiry after it opens.** A viewer stays connected until the order finishes or they disconnect.
- **One Redis connection per open stream.** Fine for thousands of viewers; for far more, one shared subscriber per API instance would be needed.
- **Updates sent while a viewer is disconnected aren't replayed;** the next connection starts with a fresh snapshot instead.
- **If Redis is down when a status changes,** the change is saved but live viewers miss that event (they see it on reconnect).

**Rider locations**
- **No location history.** Only the latest position is kept, so past routes can't be replayed or audited.
- **No "go offline" button.** A rider goes offline only by not pinging for 60 s.
- **Late pings can overwrite newer ones.** The last ping to *arrive* wins; a delayed older ping could briefly move a rider back. Client timestamps are ignored.
- **Online time uses the API server's clock.** With several API instances, their clocks must be in sync (normal on hosting platforms).
- **Latitude is limited to ±85.05°**, a Redis GEO limit (no city is affected).

**Deployment (Render free tier)**
- **The service sleeps after about 15 minutes without requests.** The next request wakes it, which takes about a minute, and the dispatch worker sleeps with it (the retry job re-queues waiting orders on wake-up).
- **The worker shares the API's process** (free tier has no background workers). On a paid plan, set `RUN_WORKER_IN_API=false` and add a worker service running `arq app.worker.WorkerSettings`.
- **Free Postgres expires after 30 days**, and free Key Value keeps nothing on disk: a restart loses rider positions (riders reappear with their next ping) and queued jobs (the retry job recovers READY orders).
- **512 MB of RAM**, shared by the API, the worker and Argon2 password hashing (see Auth below).
- **Migrations run at every start**, before uvicorn. That's fine with one instance; several instances starting at once would need a separate migration step.

**Auth**
- **Password hashing uses a lot of memory.** Argon2 runs with its library defaults: 64 MB of RAM per hash, up to one per worker thread at once. A burst of simultaneous logins or registrations can use several hundred MB, which can crash a small (512 MB) server. Lowering the Argon2 settings (e.g. OWASP's 19 MB profile) and limiting concurrent hashes would fix this.
- **Access tokens can't be revoked early.** Logout revokes the refresh token, but the current access token keeps working until it expires (at most `JWT_ACCESS_MINUTES`). The same applies to a deleted account. This is the trade-off for checking tokens without a database query.
- **No refresh token reuse detection.** If a stolen refresh token is used, we don't revoke the rest of that user's tokens.
- **No email verification, password reset, profile update or account deletion** endpoints.
- **Login throttling is per IP only** (20 attempts a minute). Someone guessing from many IPs isn't slowed down, and there's no lockout per account.
- **Used and expired refresh tokens are never deleted**, so the `refresh_tokens` table keeps growing. A periodic cleanup job can be added with the queue.
- **One admin, from config.** Changing `ADMIN_PASSWORD` later does not update an existing admin account.

**Eval hook**
- Eval actors get a random password that is never shown, so they can't log in by password; they use the returned tokens (and refresh tokens).
- Eval riders start online but still go offline after 60 s without pings. A grader that waits longer than that before dispatching must have the riders ping.
- At most `EVAL_MAX_ACTORS_PER_TYPE` actors of each type per request (200 by default).
- **The demo logins share one public password** and anyone can use them, so their orders mix with other reviewers'. Changing `DEMO_PASSWORD` later doesn't update existing demo accounts.

**Rate limiting**
- **Fixed one-minute windows.** Simple and one Redis call per request, but a caller can fit up to twice the limit around a minute boundary (e.g. 300 at 12:00:59 and 300 at 12:01:00).
- **Behind a proxy, the IP comes from `X-Forwarded-For`.** The Docker image starts uvicorn with `--proxy-headers --forwarded-allow-ips '*'`, so on Render each caller is counted by their own IP. The port isn't reachable except through Render's proxy there; anyone running the image with its port exposed directly could fake their IP with that header.
- **A stolen or shared token shares one allowance;** there's no separate per-IP cap for logged-in users.
- **If Redis is down, nothing is limited** (requests go through, a warning is logged).
- **Graders' tests:** if they register many users from one machine rather than using the eval hook, 20 registrations a minute per IP could block them. Raise `RATE_LIMIT_AUTH_PER_MINUTE` on the deployment if needed.

**Simulator**
- **Riders move in straight lines** at a fixed speed, and every rider accepts every offer, so rejections and offer timeouts are not exercised (the tests cover those).
- **It polls for offers** (`GET /offers` every second per rider), since riders have no push channel. 100 riders mean about 100 requests per second plus 20 pings per second.
- **Race checks are from the outside:** the simulator can only see what the API returns. The race tests check the database itself.
- **It creates real accounts and orders** in whatever database the server uses. Run it against a development or test deployment, not real data.
- **Times include the simulator's own delays** (polling every second), so assignment times are up to a second longer than the server's.

**Local setup**
- **The test databases live on the same Docker Postgres and Redis servers** as the development ones. The data is fully separate (`tomato_test` database, Redis db `1`), but the servers are shared. Production (Render) uses its own servers, so it is never touched by tests.
- **Local Docker credentials are fixed** (`tomato`/`tomato`) in `docker-compose.yml`. They're for local development only and must match `DATABASE_URL`.
