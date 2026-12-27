# Tomato — Food Delivery Backend

Backend for a food delivery service handling about 50,000 orders a day in one city. When food is ready, the nearest free rider is offered the order. One order never goes to two riders, a rider never carries more than their capacity, and customers watch the rider move live with an ETA.

The full brief is in [`REQUIREMENTS.md`](REQUIREMENTS.md), and the build plan and checklist are in [`PLAN.md`](PLAN.md).

> **Status:** every feature in the brief is done, including the tests and simulator (Phase 8) and the bonus features (Phase 9: rate limiting, batching, surge). Phase 10 (deploying to Render) is in progress; see [Deployment](#deployment-render) and [Feature status](#feature-status).

---

## Feature status

| Area | Requirement | Status |
|---|---|---|
| Project setup, error format, `/docs`, health check | — | Done |
| Auth: register, login, refresh, logout, roles (JWT), validation | M1 | Done |
| Eval test hook `POST /api/eval/actors` | Test hook | Done |
| Restaurant menus (add, edit, delete, view) | — | Done |
| Order state machine, idempotent creation | M2 | Done |
| Payment webhook (signed, idempotent), accept only after payment | M6 | Done |
| Rider location pings, offline after 60s | M3 | Done |
| Queue-driven dispatch, 30s offers, race safety | M4 | Done |
| Live tracking over SSE with ETA | M5 | Done |
| AI support + delay classification | M7 | Done |
| Dispatch race tests, simulator (200 orders, 100 riders) | G1, G2 | Done |
| Rate limiting (per user/IP, per endpoint group) | Bonus | Done |
| Batching 2 orders on one route to one rider | Bonus | Done |
| Surge-aware assignment | Bonus | Done |

---

## Tech stack

- **Python 3.11+** with **FastAPI** (API + OpenAPI docs) and **Pydantic** (validation)
- **PostgreSQL** via SQLAlchemy (async) and **Alembic** migrations: accounts, orders, offers, payments
- **Redis**: rider locations, presence, and realtime messages
- **arq** (job queue on Redis): the dispatch worker
- **OpenAI SDK** (any OpenAI-compatible chat API, with tool calling): AI support
- **JWT** access tokens (PyJWT) and **Argon2** password hashing
- **uv** for dependencies, **pytest** for tests, **ruff** for linting
- **Docker Compose** for local Postgres and Redis

---

## Setup

### Prerequisites
- [uv](https://docs.astral.sh/uv/) (it installs the right Python version automatically)
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (for Postgres and Redis)

### 1. Install dependencies
```bash
uv sync
```

### 2. Configure environment
Copy the template and fill in the values:
```bash
cp .env.example .env
```

Every setting is required. The app refuses to start and names any missing variable.

| Variable | What it is | Local value |
|---|---|---|
| `DATABASE_URL` | Postgres connection URL. `postgres://` URLs (as given by Render) are converted automatically. | `postgresql+asyncpg://tomato:tomato@localhost:5432/tomato` |
| `REDIS_URL` | Redis connection URL | `redis://localhost:6379/0` |
| `JWT_SECRET` | Secret used to sign access tokens. **At least 32 characters**, or the app refuses to start. | generate with `python -c "import secrets; print(secrets.token_hex(32))"` |
| `JWT_ACCESS_MINUTES` | Access token lifetime in minutes | `15` |
| `JWT_REFRESH_DAYS` | Refresh token lifetime in days | `30` |
| `ADMIN_EMAIL` | Email of the admin account created at startup if missing. If it already belongs to a non-admin account, the app refuses to start. | any unused email |
| `ADMIN_PASSWORD` | Password of that admin account | a strong password |
| `WEBHOOK_SECRET` | Secret for verifying payment webhook signatures | `whsec_aiopen_r2_test` (required value for the graders' tests) |
| `WEBHOOK_TOLERANCE_SECONDS` | A webhook signed more than this many seconds ago (or ahead) is rejected, so captured requests can't be replayed | `300` |
| `RIDER_OFFLINE_SECONDS` | A rider with no location ping for this many seconds is offline (not offered orders) | `60` |
| `DISPATCH_RADII_METERS` | Search radii around the restaurant, tried in order (JSON list) | `[3000,5000,8000]` |
| `OFFER_TIMEOUT_SECONDS` | How long a rider has to accept an offer | `30` |
| `DISPATCH_RETRY_SECONDS` | How often orders still waiting for a rider are retried. Must divide 60 (e.g. 5, 10, 15, 20, 30). | `10` |
| `BATCHING_ENABLED` | Batch 2 orders on one route (and offer only to idle riders otherwise). `false`: nearest rider with room | `true` |
| `BATCH_PICKUP_METERS` | A second order's restaurant must be this close to the first one's | `500` |
| `BATCH_MAX_DETOUR_METERS` | Most extra distance a second order may add to the rider's trip | `1500` |
| `SURGE_ENABLED` | When demand outruns nearby riders, also ask riders further away | `true` |
| `SURGE_AREA_METERS` | Area around the restaurant where waiting orders and idle riders are counted | `3000` |
| `SURGE_RATIO` | Surge when waiting orders ≥ this × idle riders (and at least one is waiting) | `1.5` |
| `SURGE_EXTRA_RADIUS_METERS` | How far dispatch looks during a surge | `13000` |
| `RUN_WORKER_IN_API` | `true`: the dispatch worker runs inside the API process (one process to run, e.g. Render's free tier). `false`: run it separately (step 5b). | `true` locally, `false` when a separate worker runs |
| `ETA_SPEED_KMH` | Average rider speed used for the ETA | `20` |
| `ETA_ROAD_FACTOR` | Straight-line distance is multiplied by this, since roads aren't straight (at least 1) | `1.3` |
| `TRACK_HEARTBEAT_SECONDS` | An idle tracking stream sends a heartbeat this often, so proxies keep it open | `15` |
| `OPENAI_API_KEY` | Key for the LLM behind AI support. **Empty = no LLM**: answers come from templates (same facts) | your key, or empty |
| `OPENAI_BASE_URL` | Any OpenAI-compatible API | `https://api.openai.com/v1` |
| `OPENAI_MODEL` | Chat model (must support tool calling) | `gpt-4o-mini` |
| `LLM_TIMEOUT_SECONDS` | Give up on one LLM call after this long (then use the template) | `15` |
| `SUPPORT_MAX_TOOL_ROUNDS` | Most tool-calling rounds per question before using the template | `4` |
| `SUPPORT_MAX_HISTORY` | Most earlier conversation messages a client may send | `10` |
| `DELAY_PAYMENT_MINUTES` | An unpaid order is late after this | `10` |
| `DELAY_ACCEPT_MINUTES` | A paid order not accepted by the restaurant is late after this | `5` |
| `DELAY_COOKING_MINUTES` | An accepted order not READY is late after this | `20` |
| `DELAY_ASSIGN_MINUTES` | A READY order without a rider is late after this | `5` |
| `DELAY_PICKUP_MINUTES` | An assigned order not picked up is late after this | `10` |
| `DELAY_DELIVERY_SLACK_MINUTES` | A picked-up order is late after its trip ETA plus this | `10` |
| `RATE_LIMIT_ENABLED` | Turns rate limiting on or off | `true` |
| `RATE_LIMIT_DEFAULT_PER_MINUTE` | Requests per minute per user (or IP without a token), for everything not listed below | `300` |
| `RATE_LIMIT_PINGS_PER_MINUTE` | Rider location pings per minute per rider | `30` |
| `RATE_LIMIT_SUPPORT_PER_MINUTE` | AI support questions per minute per user | `10` |
| `RATE_LIMIT_AUTH_PER_MINUTE` | Login and register attempts per minute per IP | `20` |
| `EVAL_ENABLED` | Turns on the `POST /api/eval/actors` test hook | `true` for local testing, `false` in real production |
| `EVAL_TOKEN_MINUTES` | Lifetime of access tokens handed out by the eval hook | `1440` (24 hours) |
| `EVAL_SPREAD_METERS` | Eval restaurants are placed randomly within this distance of `near` | `2000` |
| `EVAL_MAX_ACTORS_PER_TYPE` | Most riders, restaurants and customers one eval request may create (each) | `200` |
| `TEST_DATABASE_URL` | Postgres database used **only by tests**. Must differ from `DATABASE_URL`. | `postgresql+asyncpg://tomato:tomato@localhost:5432/tomato_test` |
| `TEST_REDIS_URL` | Redis database used **only by tests**. Must differ from `REDIS_URL`. | `redis://localhost:6379/1` |

### 3. Start Postgres and Redis
```bash
docker compose up -d
```

### 4. Run database migrations
```bash
uv run alembic upgrade head
```

### 5. Run the API
```bash
uv run uvicorn app.main:app --reload --port 8010
```
- API docs (Swagger UI): http://localhost:8010/docs
- Health check: http://localhost:8010/health

Any free port works; 8010 is just an example. On startup, the admin account from `ADMIN_EMAIL` / `ADMIN_PASSWORD` is created if it doesn't exist yet.

### 5b. Run the dispatch worker (only if `RUN_WORKER_IN_API=false`)
```bash
uv run arq app.worker.WorkerSettings
```
Without a worker (in either form), orders reach `READY` but are never offered to riders. Several workers can run at once; each job runs on only one of them.

### 6. Run the tests
Postgres and Redis must be running (step 3).
```bash
uv run pytest
```
Tests never touch the main databases. At the start of each run, the test setup:
- switches the app to `TEST_DATABASE_URL` and `TEST_REDIS_URL`
- refuses to run if either one is the same as the main setting
- creates the test Postgres database if it doesn't exist and migrates it to the latest schema
- empties all test tables and the test Redis database

Lint:
```bash
uv run ruff check .
```

---

## Usage

### API documentation
Interactive OpenAPI docs are at **`/docs`**, and the raw spec is at `/openapi.json`. Each endpoint lists who may call it, its request and response bodies, required headers and possible errors. Click **Authorize** in `/docs` and paste an access token to try protected endpoints.

### Roles and authentication
There are four roles: **customer**, **restaurant**, **rider** and **admin**.

- Customers, restaurants and riders sign up with `POST /api/auth/register`. Admins can't sign up; one admin account is created from the server config.
- Every protected request sends `Authorization: Bearer <access_token>`.
- Access tokens are short-lived (`JWT_ACCESS_MINUTES`, 15 by default). When one expires, call `POST /api/auth/refresh` with the refresh token to get a new pair. Each refresh token works **once**; always keep the newest one.
- `POST /api/auth/logout` revokes a refresh token.

**Register** (the `role` decides the extra fields):
```bash
# Customer: needs phone
curl -X POST http://localhost:8010/api/auth/register -H "Content-Type: application/json" \
  -d '{"role":"customer","email":"asha@example.com","password":"password123","name":"Asha","phone":"+919876543210"}'

# Restaurant: needs address and the pickup location
curl -X POST http://localhost:8010/api/auth/register -H "Content-Type: application/json" \
  -d '{"role":"restaurant","email":"biryani@example.com","password":"password123","name":"Biryani House","address":"1 Park Street","lat":22.5526,"lng":88.3520}'

# Rider: capacity = orders carried at once (1 to 5, default 2)
curl -X POST http://localhost:8010/api/auth/register -H "Content-Type: application/json" \
  -d '{"role":"rider","email":"ravi@example.com","password":"password123","name":"Ravi","capacity":2}'
```
Response (`201`):
```json
{
  "access_token": "eyJ...",
  "refresh_token": "Xk3...",
  "token_type": "bearer",
  "expires_in": 900,
  "user": { "id": "3f2b...", "email": "ravi@example.com", "role": "rider", "name": "Ravi",
            "phone": null, "created_at": "...", "restaurant": null, "rider": { "capacity": 2 } }
}
```

**Login, refresh, logout, who am I:**
```bash
curl -X POST http://localhost:8010/api/auth/login -H "Content-Type: application/json" \
  -d '{"email":"ravi@example.com","password":"password123"}'

curl -X POST http://localhost:8010/api/auth/refresh -H "Content-Type: application/json" \
  -d '{"refresh_token":"<refresh_token>"}'

curl -X POST http://localhost:8010/api/auth/logout -H "Content-Type: application/json" \
  -d '{"refresh_token":"<refresh_token>"}'

curl http://localhost:8010/api/auth/me -H "Authorization: Bearer <access_token>"
```

### Test hook: create actors
Enabled only when `EVAL_ENABLED=true` (otherwise it returns `404`). Used by automated tests to get ready-made accounts.
```bash
curl -X POST http://localhost:8010/api/eval/actors -H "Content-Type: application/json" \
  -d '{"riders":3,"restaurants":1,"customers":2,"near":{"lat":22.5726,"lng":88.3639},"rider_capacity":2}'
```
Response (`200`):
```json
{
  "riders":      [{ "id": "...", "token": "eyJ...", "refresh_token": "...", "capacity": 2,
                    "lat": 22.5791, "lng": 88.3673 }],
  "restaurants": [{ "id": "...", "token": "eyJ...", "refresh_token": "...",
                    "lat": 22.5702, "lng": 88.3591,
                    "menu": [{ "id": "...", "name": "Chicken Biryani", "price": 250.0 }, "..."] }],
  "customers":   [{ "id": "...", "token": "eyJ...", "refresh_token": "..." }]
}
```
- Actors are real accounts, created through the same code as `/api/auth/register`.
- Each restaurant gets a ready-made menu (Chicken Biryani 250, Paneer Roll 120, Mango Lassi 60), so tests can order straight away.
- `token` is an access token valid for `EVAL_TOKEN_MINUTES` (24 hours by default), so long test runs don't hit expiry.
- Restaurants and riders are placed randomly within `EVAL_SPREAD_METERS` (2 km by default) of `near`, and their `lat`/`lng` are returned. `near.lat` must be within ±85°.
- Riders start **online** at their returned `lat`/`lng`, as if they had just sent a location ping. Like any rider, they go offline after `RIDER_OFFLINE_SECONDS` (60) without a ping.
- At most `EVAL_MAX_ACTORS_PER_TYPE` (200 by default) of each type per request.

### Menus
Restaurants manage their own menu; anyone logged in can view a restaurant's menu.
```bash
# Restaurant adds an item (price: > 0, at most 2 decimals)
curl -X POST http://localhost:8010/api/restaurants/me/menu -H "Authorization: Bearer <restaurant_token>" \
  -H "Content-Type: application/json" -d '{"name":"Masala Dosa","price":90}'

# Change price or switch it off (only the fields you send change)
curl -X PATCH http://localhost:8010/api/restaurants/me/menu/<item_id> -H "Authorization: Bearer <restaurant_token>" \
  -H "Content-Type: application/json" -d '{"is_available":false}'

curl -X DELETE http://localhost:8010/api/restaurants/me/menu/<item_id> -H "Authorization: Bearer <restaurant_token>"

# Anyone logged in: view a menu (includes switched-off items, with is_available=false)
curl http://localhost:8010/api/restaurants/<restaurant_id>/menu -H "Authorization: Bearer <token>"
```
Orders copy each item's name and price, so editing or deleting a menu item never changes past orders.

### Orders
**Place an order** (customers only). The `Idempotency-Key` header is required: use a new random value for each new order, and **the same value when retrying**, so a retry never creates a second order.
```bash
curl -X POST http://localhost:8010/api/orders -H "Authorization: Bearer <customer_token>" \
  -H "Idempotency-Key: 6f1c2a90-..." -H "Content-Type: application/json" -d '{
    "restaurant_id": "<restaurant_id>",
    "items": [
      {"menu_item_id": "<menu_item_id>", "quantity": 2},
      {"name": "Extra raita", "quantity": 1, "unit_price": 30}
    ],
    "delivery": {"lat": 22.58, "lng": 88.37, "address": "12 Lake Road"}
  }'
```
- Each item is either a menu item (`menu_item_id` + `quantity`, priced from the menu) or free-form (`name` + `quantity` + `unit_price`). Both kinds can be mixed. 1 to 50 lines, quantity 1 to 50.
- `total` is calculated by the server and returned as a plain number (e.g. `560.0`).
- Retry with the same key and same body: `201` with the **same** order and header `Idempotent-Replayed: true`. Same key with a different body: `409 IDEMPOTENCY_KEY_REUSED`. Keys are per customer.

Response (`201`), also returned by `GET /api/orders/{id}`:
```json
{
  "id": "...", "status": "PLACED", "total": 530.0, "payment_status": "UNPAID",
  "customer_id": "...", "restaurant_id": "...", "rider_id": null,
  "items": [{ "menu_item_id": "...", "name": "Chicken Biryani", "unit_price": 250.0, "quantity": 2, "line_total": 500.0 },
            { "menu_item_id": null, "name": "Extra raita", "unit_price": 30.0, "quantity": 1, "line_total": 30.0 }],
  "delivery": { "lat": 22.58, "lng": 88.37, "address": "12 Lake Road" },
  "cancel_reason": null, "created_at": "...", "updated_at": "..."
}
```

**View an order:** `GET /api/orders/{id}`. Visible to its customer, its restaurant, its assigned rider and admins. Everyone else gets `404` (so order ids can't be probed).

**Change status:** `POST /api/orders/{id}/status` with `{"status": "...", "reason": "optional, max 500 chars"}`.
```
PLACED ──► ACCEPTED ──► READY ──► PICKED_UP ──► DELIVERED
   │           │          │
   └───────────┴──────────┴──► CANCELLED
```
| Change | Who may do it |
|---|---|
| PLACED → ACCEPTED, ACCEPTED → READY | the order's restaurant, admin |
| READY → PICKED_UP, PICKED_UP → DELIVERED | the order's assigned rider, admin |
| PLACED → CANCELLED | customer, restaurant, admin |
| ACCEPTED → CANCELLED | restaurant, admin |
| READY → CANCELLED | admin |
| anything after PICKED_UP, or from DELIVERED/CANCELLED | nobody |

If two requests change the same order at the same moment, exactly one wins; the other gets `409`. Every change is recorded in the `order_events` table (who, from, to, reason, when).

**Payment first:** `PLACED → ACCEPTED` is only allowed once the order's `payment_status` is `PAID` (set by the payment webhook below). Until then everyone, admin included, gets `409 PAYMENT_REQUIRED`. Cancelling an unpaid order is allowed.

### Payment webhook
`POST /api/payments/webhook` is called by the payment provider, not by users. There is no login; the signature is the authentication.
```
X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(WEBHOOK_SECRET, "<t>.<raw body>")>
```
```json
{"id": "evt_123", "type": "payment.succeeded", "data": {"order_id": "<order id>", "amount": 530.0}}
```
Signing an event from the command line (for manual testing):
```bash
BODY='{"id":"evt_123","type":"payment.succeeded","data":{"order_id":"<order id>","amount":530.0}}'
T=$(date +%s)
SIG=$(printf '%s' "$T.$BODY" | openssl dgst -sha256 -hmac "whsec_aiopen_r2_test" | sed 's/^.* //')
curl -X POST http://localhost:8010/api/payments/webhook -H "Content-Type: application/json" \
  -H "X-Signature: t=$T,v1=$SIG" -d "$BODY"
```
Response (`200`): `{"received": true, "duplicate": false, "result": "PAID"}`

| Situation | Response | Order |
|---|---|---|
| `payment.succeeded`, amount equals `total` | `200`, `result: PAID` | becomes `PAID` |
| Same event `id` sent again | `200`, `duplicate: true`, the original result | unchanged |
| New event `id` for an already paid order | `200`, `result: ALREADY_PAID` | unchanged |
| Payment for a cancelled order | `200`, `result: ORDER_CANCELLED` | unchanged (refunds are out of scope) |
| Other event types (e.g. `payment.failed`) | `200`, `result: IGNORED` | unchanged |
| Signature missing or wrong, or timestamp older/newer than `WEBHOOK_TOLERANCE_SECONDS` | `401 INVALID_SIGNATURE` | unchanged |
| Unknown `order_id` | `404 ORDER_NOT_FOUND` (not stored, so a retry can succeed later) | — |
| `amount` differs from `total` | `422 AMOUNT_MISMATCH` with `expected` and `received` (not stored) | stays `UNPAID` |

`amount` is in rupees, like `total`; `560` and `560.0` are both accepted.

### Rider locations
Riders send their position every 5 seconds while working. Only the rider themself can send it (`rider_id` must be their own id).
```bash
curl -X POST http://localhost:8010/api/riders/<rider_id>/location -H "Authorization: Bearer <rider_token>" \
  -H "Content-Type: application/json" -d '{"lat":22.5801,"lng":88.3702}'
```
Response (`200`):
```json
{ "rider_id": "...", "lat": 22.5801, "lng": 88.3702, "online": true, "last_seen": "2026-12-26T18:41:47.126Z" }
```
- Each ping marks the rider **online**. With no ping for `RIDER_OFFLINE_SECONDS` (60), they're **offline** and won't be offered orders. The next ping brings them back.
- Extra fields (`heading`, `speed`, ...) are accepted and ignored. Latitude must be within ±85.05° (a Redis GEO limit).
- Only the latest position is kept; there is no location history.

### Rider offers (dispatch)
When a restaurant marks an order `READY` (and it's paid, since it was accepted), the worker offers it to the nearest free online rider. The rider sees it in their offers and has `OFFER_TIMEOUT_SECONDS` (30) to answer.
```bash
# The rider's open offers (the rider themself, or an admin)
curl http://localhost:8010/api/riders/<rider_id>/offers -H "Authorization: Bearer <rider_token>"
```
Response (`200`):
```json
{ "offers": [{ "offer_id": "...", "order_id": "...", "status": "PENDING",
               "expires_at": "2026-12-26T19:02:43.195Z", "distance_meters": 870.5,
               "batch_with_order_id": null, "surge": false }] }
```
`batch_with_order_id` is set on a **batched offer**: the rider already has that order and hasn't picked it up yet, and this one's restaurant is close by, so both can be picked up on one trip. `surge` is `true` when the offer reached the rider through the wider surge radius, so the pickup may be far (see [How dispatch works](#how-dispatch-works)).
```bash
# Accept: the order is now this rider's (order.rider_id is set; status stays READY until PICKED_UP)
curl -X POST http://localhost:8010/api/riders/<rider_id>/offers/<offer_id>/accept -H "Authorization: Bearer <rider_token>"

# Reject: the next rider gets the offer straight away
curl -X POST http://localhost:8010/api/riders/<rider_id>/offers/<offer_id>/reject -H "Authorization: Bearer <rider_token>"
```
Both return the offer with its new `status` (`ACCEPTED` or `REJECTED`). Only the rider themself may accept or reject.

- **Who is asked:** online riders within 3 km of the restaurant, nearest first; if none is free, 5 km, then 8 km (`DISPATCH_RADII_METERS`). A rider is free if their orders in hand plus their open offers are below their capacity.
- **One offer at a time per order.** If it expires or is rejected, the next nearest free rider is asked. A rider who passed is skipped until everyone in range has been tried; then the search starts over.
- **Nobody free:** retried every `DISPATCH_RETRY_SECONDS` (10) until a rider accepts or the order is cancelled.
- **Cancelling** an order withdraws its open offer (`CANCELLED`). **Delivering or cancelling** frees a slot in the rider's capacity.

### Live tracking (SSE)
`GET /api/orders/{id}/track` is a [Server-Sent Events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events) stream. The connection stays open and the server pushes events as things happen. Anyone who can view the order may track it (its customer, restaurant, assigned rider, admin); others get `404`.

```bash
# -N: print events as they arrive
curl -N http://localhost:8010/api/orders/<order_id>/track -H "Authorization: Bearer <customer_token>"
```
In a browser, `EventSource` can't send headers, so pass the token in the URL:
```js
const stream = new EventSource(`/api/orders/${orderId}/track?token=${accessToken}`);
stream.addEventListener("snapshot", (e) => render(JSON.parse(e.data)));
stream.addEventListener("status", (e) => render(JSON.parse(e.data)));
stream.addEventListener("location", (e) => moveRider(JSON.parse(e.data)));
```
What arrives:
```
event: snapshot
data: {"order_id": "...", "status": "READY", "rider_id": "...", "rider_location": {"lat": 12.9806, "lng": 77.5936, "at": "2026-12-26T19:16:02+00:00"}, "eta_seconds": 598}

event: location
data: {"order_id": "...", "rider_id": "...", "lat": 12.9673, "lng": 77.5783, "at": "2026-12-26T19:16:07+00:00", "eta_seconds": 260}

: heartbeat

event: status
data: {"order_id": "...", "status": "DELIVERED", "rider_id": "...", "eta_seconds": null}
```
| Event | When | Data |
|---|---|---|
| `snapshot` | first, on connect | `order_id`, `status`, `rider_id`, `rider_location` (`{lat, lng, at}` or null), `eta_seconds` |
| `status` | status changed, or a rider was assigned | `order_id`, `status`, `rider_id`, `eta_seconds` |
| `location` | the assigned rider pinged (about every 5 s) | `order_id`, `rider_id`, `lat`, `lng`, `at`, `eta_seconds` |
| `: heartbeat` (comment) | nothing else sent for `TRACK_HEARTBEAT_SECONDS` | — |

- **ETA** (`eta_seconds`, until the food arrives): straight-line distance × `ETA_ROAD_FACTOR` (1.3) at `ETA_SPEED_KMH` (20). Before pickup it covers rider → restaurant → customer; after pickup, rider → customer. It's `null` before a rider is assigned, while the rider's position is unknown, and once the order is finished.
- **End:** after `DELIVERED` or `CANCELLED`, the final `status` event is sent and the server closes the stream. Tracking a finished order returns one snapshot and closes.
- **Reconnecting** (e.g. after a network drop; `EventSource` does it automatically) starts again with a fresh snapshot, so nothing needs replaying.

### AI support
`POST /api/support/ask` answers questions like "where is my order?" and "why is it late?" about one order, using only real data. Anyone who can view the order may ask (its customer, restaurant, assigned rider, admin); others get `404`.
```bash
curl -X POST http://localhost:8010/api/support/ask -H "Authorization: Bearer <customer_token>" \
  -H "Content-Type: application/json" -d '{
    "order_id": "<order_id>",
    "question": "Why is it taking so long?",
    "history": [
      {"role": "user", "content": "Where is my order?"},
      {"role": "assistant", "content": "The restaurant is preparing your order."}
    ]
  }'
```
Response (`200`):
```json
{
  "answer": "The restaurant is taking longer than usual to prepare the food. Biryani House is preparing your order.",
  "answered_by": "fallback",
  "order_id": "...",
  "status": "ACCEPTED",
  "eta_seconds": null,
  "delay": { "late": true, "reason": "KITCHEN_SLOW", "stage": "cooking",
             "minutes_in_stage": 26.5, "limit_minutes": 20.0 },
  "tools_used": ["get_order_status", "get_rider_location", "classify_delay"]
}
```
- `answer` is for people. `status`, `eta_seconds` and `delay` always come straight from the server's data, so apps can rely on them whatever the wording.
- `answered_by` is `llm`, or `fallback` when a templated answer was used: no `OPENAI_API_KEY`, the LLM failed or timed out, or its answer didn't pass the fact check.
- **Conversation:** send earlier messages in `history`, oldest first (up to 10, each up to 2000 characters; the question up to 1000). Only `user` and `assistant` roles are accepted. Each conversation is about one order.
- **To use the LLM,** put your key in `OPENAI_API_KEY` (and optionally another OpenAI-compatible `OPENAI_BASE_URL` / `OPENAI_MODEL`) and restart. The deployment uses OpenRouter: `OPENAI_BASE_URL=https://openrouter.ai/api/v1`, `OPENAI_MODEL=nvidia/nemotron-3.5-super-vl:free` (free, supports tool calling; free models are rate-limited, and over the limit the answers fall back to templates). Also tested with Groq: `OPENAI_BASE_URL=https://api.groq.com/openai/v1`, `OPENAI_MODEL=openai/gpt-oss-120b`.

### Late orders (ops)
Admins see every active order that is late right now, most overdue first:
```bash
curl "http://localhost:8010/api/admin/delays?limit=50" -H "Authorization: Bearer <admin_token>"
curl "http://localhost:8010/api/admin/delays?reason=NO_RIDER_AVAILABLE" -H "Authorization: Bearer <admin_token>"
```
```json
{ "count": 3,
  "orders": [{ "order_id": "...", "status": "ACCEPTED", "restaurant_id": "...", "rider_id": null,
               "reason": "KITCHEN_SLOW", "stage": "cooking", "minutes_in_stage": 41.0, "limit_minutes": 20.0 }] }
```
An order is late when it has spent longer in its current stage than that stage's limit (set in `.env`):

| Stage | Starts when | Limit | Reason when over it |
|---|---|---|---|
| payment | order placed | 10 min | `PAYMENT_PENDING` |
| restaurant_accept | payment received | 5 min | `RESTAURANT_SLOW_TO_ACCEPT` |
| cooking | restaurant accepted | 20 min | `KITCHEN_SLOW` |
| finding_rider | food READY | 5 min | `NO_RIDER_AVAILABLE`, or `RIDER_OFFERS_DECLINED` if riders rejected or let offers expire |
| pickup | a rider accepted | 10 min | `RIDER_SLOW_TO_PICKUP` |
| delivery | rider picked up | trip ETA + 10 min | `DELIVERY_SLOW` |

In the pickup and delivery stages, a late order whose rider stopped sending locations gets `RIDER_OFFLINE` instead. Orders within their limit are `ON_TIME` (shown in support answers, not in this list). `count` is the number of late orders before `limit` is applied.

### Simulator (200 orders, 100 moving riders)
`scripts/simulate.py` plays every role against a running server, over HTTP only, so it works locally or against the deployed URL:
1. Creates 20 restaurants, 100 customers and 100 riders (capacity 2) with the eval hook.
2. Customers place 200 orders spread over 60 s and pay through the signed webhook.
3. Restaurants accept, "cook" (5 to 15 min, sped up), and mark `READY`.
4. Riders ping every 5 s, accept every offer, ride to the restaurant (`PICKED_UP`) and on to the customer (`DELIVERED`). Idle riders wander.

The server needs `EVAL_ENABLED=true`, a running worker, and the same `WEBHOOK_SECRET` (read from the environment or `.env`, or pass `--webhook-secret`).
```bash
# Terminal 1: the API with the eval hook and the worker on
EVAL_ENABLED=true RUN_WORKER_IN_API=true uv run uvicorn app.main:app --port 8010
# (PowerShell: $env:EVAL_ENABLED='true'; $env:RUN_WORKER_IN_API='true'; uv run uvicorn ...)

# Terminal 2
uv run python scripts/simulate.py --base-url http://localhost:8010
uv run python scripts/simulate.py --base-url http://localhost:8010 --orders 50 --riders 20 --speed 20
# Riders spread over 12 km, so some are beyond 8 km and only surge reaches them
uv run python scripts/simulate.py --base-url http://localhost:8010 --orders 100 --riders 30 --rider-area 12000 --speed 20
```
Options: `--orders`, `--riders`, `--restaurants`, `--customers`, `--near LAT LNG`, `--rider-area` (meters around `--near` where riders start and roam, default 2000), `--capacity`, `--speed` (riders move and kitchens cook this many times faster than real life, default 10), `--ramp` (seconds over which orders are placed), `--ping-seconds`, `--poll-seconds`, `--timeout`. Dispatch, offer timeouts and pings run at real speed; a default run takes about 5 minutes.

It ends with a summary and four checks, and exits with code `1` if any fails:
```
Tomato simulation: 200 orders, 100 riders (capacity 2), speed x10, took 3m51s
Orders:    200 placed, 200 delivered, stuck: none
Assign:    READY -> rider accepted   p50 6.9s  p95 11.3s  max 15.0s  (n=200)
Delivery:  placed -> delivered       p50 112.5s  p95 164.6s  max 179.7s  (n=200)
Offers:    200 seen, 200 accepted, refused: none, foreign ignored: 0
Batched:   47 orders joined a rider's trip to a nearby restaurant
Surge:     0 orders reached a rider through the surge radius
Errors:    none
Checks:
  [PASS] no order went to two riders
  [PASS] no rider held more than their capacity
  [PASS] server agrees on every order's rider
  [PASS] every order delivered
```
- **Two riders:** the simulator remembers who got each order; a second successful accept for the same order is a failure.
- **Capacity:** each rider's orders (accepted, not yet delivered) must never exceed their capacity.
- **Server agrees:** at the end, each order's `rider_id` from `GET /api/orders/{id}` must be the rider who accepted it.
- **Batched** counts accepted offers with a `batch_with_order_id`; **Surge** counts accepted offers with `surge: true`. With the default 2 km rider area everyone is within the normal radii, so surge stays at 0; the 12 km run above gave `Surge: 6` (100 of 100 delivered, all checks passed).
- Times are real seconds. "Foreign" offers are for orders this run didn't place (e.g. left over from an earlier run nearby); they're ignored.

### Error format
Every error, from any endpoint, has the same shape:
```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request is invalid",
    "details": { "errors": [{ "field": "body.capacity", "message": "Input should be less than or equal to 5" }] }
  }
}
```

| Status | Code | When |
|---|---|---|
| 400 | `IDEMPOTENCY_KEY_REQUIRED` | `POST /api/orders` without an `Idempotency-Key` header |
| 401 | `AUTH_REQUIRED` | No `Authorization` header on a protected endpoint |
| 401 | `TOKEN_INVALID` | Access token is malformed or has a bad signature |
| 401 | `TOKEN_EXPIRED` | Access token has expired (use `/api/auth/refresh`) |
| 401 | `INVALID_CREDENTIALS` | Wrong email or password |
| 401 | `REFRESH_TOKEN_INVALID` | Refresh token is unknown, already used, revoked or expired |
| 401 | `INVALID_SIGNATURE` | Payment webhook signature is missing, malformed, wrong, or too old |
| 403 | `FORBIDDEN` | Your role isn't allowed to do this |
| 404 | `NOT_FOUND` | Unknown route (or eval hook disabled) |
| 404 | `USER_NOT_FOUND` | The account behind a token no longer exists |
| 404 | `RESTAURANT_NOT_FOUND` | Unknown restaurant id |
| 404 | `MENU_ITEM_NOT_FOUND` | Menu item doesn't exist or belongs to another restaurant |
| 404 | `ORDER_NOT_FOUND` | Order doesn't exist or you may not see it |
| 404 | `OFFER_NOT_FOUND` | No such offer for this rider |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method for a route |
| 409 | `EMAIL_TAKEN` | An account with this email already exists |
| 409 | `IDEMPOTENCY_KEY_REUSED` | This `Idempotency-Key` was already used for a different order (`details.order_id`) |
| 409 | `INVALID_TRANSITION` | The status change isn't allowed from the current status (`details.allowed_next`) |
| 409 | `STATUS_CONFLICT` | Someone else changed the order at the same moment; fetch it and retry |
| 409 | `PAYMENT_REQUIRED` | Accepting an order that isn't paid yet |
| 409 | `OFFER_EXPIRED` | The offer's time ran out |
| 409 | `OFFER_NOT_PENDING` | The offer was already accepted, rejected or cancelled (`details.status`) |
| 409 | `RIDER_AT_CAPACITY` | The rider already carries as many orders as their capacity allows |
| 409 | `ORDER_UNAVAILABLE` | The order no longer needs a rider |
| 422 | `VALIDATION_ERROR` | Request body, query or path is invalid (`details.errors` lists each field) |
| 422 | `ITEM_NOT_IN_RESTAURANT` | A `menu_item_id` isn't on this restaurant's menu (`details.not_in_restaurant`) |
| 422 | `ITEM_UNAVAILABLE` | A menu item is switched off (`details.unavailable`) |
| 422 | `AMOUNT_MISMATCH` | Payment amount differs from the order total (`details.expected`, `details.received`) |
| 429 | `RATE_LIMITED` | Too many requests this minute (`Retry-After` header; `details.group`, `details.limit_per_minute`, `details.retry_after_seconds`) |
| 500 | `INTERNAL_ERROR` | Unexpected server error (internal details are never exposed) |
| 503 | `SERVICE_UNAVAILABLE` | Health check: Postgres or Redis unreachable |

### Rate limits
Requests are counted per minute, per caller, in four separate groups:

| Group | Endpoints | Counted per | Limit (default) |
|---|---|---|---|
| auth | `POST /api/auth/login`, `POST /api/auth/register` | IP | 20/min |
| pings | `POST /api/riders/{id}/location` | user | 30/min (riders send 12) |
| support | `POST /api/support/ask` | user | 10/min |
| general | every other `/api/...` request | user | 300/min |

"User" is the user in a valid access token (header, or `?token=` on the tracking stream); requests without one are counted by IP. Not limited: the payment webhook, the eval hook, `/docs`, `/health`.

Every limited response carries `X-RateLimit-Limit` and `X-RateLimit-Remaining`. Over the limit:
```
HTTP/1.1 429 Too Many Requests
Retry-After: 37
{"error": {"code": "RATE_LIMITED", "message": "Too many requests. Try again in 37 s.",
           "details": {"group": "pings", "limit_per_minute": 30, "retry_after_seconds": 37}}}
```

### Endpoints available now
| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/auth/register` | Public | Register a customer, restaurant or rider |
| POST | `/api/auth/login` | Public | Log in with email + password |
| POST | `/api/auth/refresh` | Public (refresh token) | Get a new access + refresh token |
| POST | `/api/auth/logout` | Public (refresh token) | Revoke a refresh token |
| GET | `/api/auth/me` | Any role | The logged-in account |
| POST | `/api/restaurants/me/menu` | Restaurant | Add a menu item |
| PATCH | `/api/restaurants/me/menu/{item_id}` | Restaurant | Edit own menu item |
| DELETE | `/api/restaurants/me/menu/{item_id}` | Restaurant | Delete own menu item |
| GET | `/api/restaurants/{restaurant_id}/menu` | Any role | View a restaurant's menu |
| POST | `/api/orders` | Customer | Place an order (`Idempotency-Key` header required) |
| GET | `/api/orders/{order_id}` | Order's customer/restaurant/rider, admin | View an order |
| POST | `/api/orders/{order_id}/status` | Depends on the change (see table above) | Move an order to a new status |
| GET | `/api/orders/{order_id}/track` | Order's customer/restaurant/rider, admin (header or `?token=`) | Live tracking stream (SSE) |
| POST | `/api/payments/webhook` | Signed (`X-Signature`) | Payment provider events |
| POST | `/api/support/ask` | Order's customer/restaurant/rider, admin | Ask about an order (AI support) |
| GET | `/api/admin/delays` | Admin | Late orders right now, with reasons |
| POST | `/api/riders/{rider_id}/location` | That rider | Send current location (every 5 s) |
| GET | `/api/riders/{rider_id}/offers` | That rider, admin | Open offers |
| POST | `/api/riders/{rider_id}/offers/{offer_id}/accept` | That rider | Accept an offer |
| POST | `/api/riders/{rider_id}/offers/{offer_id}/reject` | That rider | Reject an offer |
| POST | `/api/eval/actors` | Public, test-only | Create test actors (needs `EVAL_ENABLED=true`) |
| GET | `/health` | Public | Checks Postgres and Redis |
| GET | `/docs` | Public | OpenAPI docs |

---

## Architecture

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
Dockerfile         The image Render runs: migrations, then uvicorn
render.yaml        Render Blueprint: web service, Postgres, Key Value (free tier)
tests/             Unit and integration tests (cases listed in TEST_CASES.md)
  test_races.py    Dispatch race tests (many riders, workers and requests at once)
```

### How authentication works
1. **Register/login**: the auth service hashes or checks the password (Argon2, run in a background thread so it doesn't block other requests). It then creates an access token (JWT with user id + role) and a refresh token (random string; only its SHA-256 hash is stored). A login with an unknown email still runs a full password check against a dummy hash, so response time doesn't reveal which emails have accounts.
2. **Every protected request**: `CurrentUser` reads the user id and role from the access token alone, with no database query, so auth stays fast under load. `require_roles(...)` then checks the role.
3. **Refresh**: one conditional `UPDATE ... WHERE not revoked AND not expired` marks the old refresh token used and returns its owner. If the same token is sent twice at the same moment, only one request wins.

### How orders work
1. **Create**: the service first looks for an order with this customer's `Idempotency-Key`. If found, it compares a SHA-256 fingerprint of the request body: same body returns the saved order, different body is `409`. Otherwise it prices the items from the menu, inserts the order and its items, and records a `PLACED` event in one transaction. A unique constraint on (customer, key) means two identical requests arriving together still create one order: the loser's insert fails, it rolls back and returns the winner's order.
2. **Change status**: `state_machine.check_transition` checks that the change is legal and the caller's role may make it. Then one conditional `UPDATE orders SET status = new WHERE id = ... AND status = current` applies it. If another request changed the order in between, zero rows match and the caller gets `409 STATUS_CONFLICT`, so two changes can never both win. The event row is written in the same transaction.
3. **Accepting** needs `payment_status = PAID`. This is checked before the status update; it's safe because an order never goes from paid back to unpaid.
4. **Money** is stored as `NUMERIC(12,2)` and handled as `Decimal` in code (no float rounding errors), then sent as a plain JSON number.

### How payments work
1. **Signature first**: before the body is even validated, the raw request bytes are checked against `X-Signature` (HMAC-SHA256 with `WEBHOOK_SECRET`, constant-time comparison, timestamp within `WEBHOOK_TOLERANCE_SECONDS`). Anything else is `401`.
2. **Seen before?** The provider's event `id` is the primary key of `payment_events`. If it's already there, the stored result is returned and nothing changes.
3. **Mark paid**: for `payment.succeeded`, after checking the order exists and the amount matches, one conditional `UPDATE orders SET payment_status = 'PAID' WHERE payment_status = 'UNPAID' AND status <> 'CANCELLED'` runs, and the event is stored in the same transaction.
4. **Same event twice at once**: both requests may pass step 2. The order row lock makes the second update wait and then match nothing, and the second insert of the same event id does nothing, so the second request just reports the first one's result as a duplicate.

### How rider locations work
Pings arrive every 5 seconds per rider and only the latest position matters, so they live in **Redis only** (nothing is written to Postgres):
- `riders:geo`: a Redis GEO set, rider id → latest position. It answers "which riders are within X meters of this point, nearest first" in one command (`GEOSEARCH`).
- `riders:last_seen`: a sorted set, rider id → time of the last ping.
- Each ping is also published on the Redis channel `rider:<id>:location`; live tracking streams listen there, so no database lookup happens per ping.

One ping is one round trip to Redis: the three commands above run together as a transaction.

**Online** means "last ping at most `RIDER_OFFLINE_SECONDS` ago". The nearest-rider search (used by dispatch) checks each candidate's last-seen time itself, so a rider drops out at exactly 60 s with no background job. A separate cleanup (`remove_offline_riders`) deletes stale riders from both sets in one atomic Redis script, so a rider who pings mid-cleanup can't be removed by mistake. The worker runs it every 5 seconds.

### How dispatch works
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

### How live tracking works
Nothing polls the database. Changes are pushed through Redis Pub/Sub, so they reach viewers on any API instance instantly:
- Every status change, and a rider accepting, publishes `{status, rider_id}` on `order:<id>:events` (after the database commit).
- Every rider ping is already published on `rider:<id>:location` (see rider locations).

For each viewer, the stream:
1. **Subscribes to the order's channel first, then reads the order once** from Postgres (a short session that is closed right away). A change made in between still arrives as a message, so nothing is missed. The open stream holds no database connection.
2. If a rider is assigned, subscribes to their location channel and reads their last position from Redis, then sends the `snapshot`.
3. Forwards order messages as `status` events. If a rider was just assigned, it switches to that rider's channel. Messages it already knows, or older ones (statuses only move forward), are skipped.
4. Forwards the rider's pings as `location` events, each with a freshly computed ETA (pure math, no I/O).
5. Sends a heartbeat comment when idle, and stops after `DELIVERED`/`CANCELLED` or when the viewer disconnects (the Redis subscription is then closed).

### How AI support works
1. **Access:** the same check as `GET /api/orders/{id}`; not yours is `404`.
2. **Snapshot:** one consistent read of the order: status, items, timeline (status changes, offers), rider position from Redis, ETA, and the delay classification.
3. **Tool-calling loop** (only if `OPENAI_API_KEY` is set): the model gets a system prompt (facts only from tools, never claim a later status, only talk about this order), the client's `history` and the question. When it asks for tools (`get_order_status`, `get_rider_location`, `get_order_timeline`, `classify_delay`), their results from the snapshot are sent back, up to `SUPPORT_MAX_TOOL_ROUNDS` rounds. **Tools take no arguments**: they only read the order from the request, so the model can't look at other orders, whatever the question says.
4. **Fact check:** the final answer is scanned for claims of a status the order hasn't reached ("has been delivered" while it's on the way, "was cancelled" when it wasn't). Future or negated phrases ("will be delivered", "hasn't been picked up") are fine.
5. **Fallback:** if the LLM is off, fails, times out, loops too long, or fails the check, a templated answer is built from the same snapshot. Questions with words like "late", "delay", "why", "long" get the delay explanation; anything else gets the status.
6. The response always carries the real `status`, `eta_seconds` and `delay` from step 2.

**Delay classification** is plain rules (no LLM), so ops numbers are predictable: each active order is in one stage, each stage has a limit, and the stage over its limit names the reason (see [Late orders](#late-orders-ops)). The admin list classifies all active orders with one SQL query (per-order details come from indexed subqueries) plus one Redis call for the riders' last pings.

### Data model
- `users`: every account (email unique and stored lowercase, Argon2 password hash, role, name, phone).
- `restaurants` / `riders`: extra details for those roles. They share the user's id, so a restaurant's id **is** its user id.
- `refresh_tokens`: hashed refresh tokens with expiry and revocation time.
- `menu_items`: a restaurant's dishes (name, price, available or not).
- `orders`: customer, restaurant, rider (empty until dispatch), status, total, payment status and paid time, delivery location and address, idempotency key + body fingerprint (unique per customer), cancel reason. Indexed by customer, restaurant, rider and status.
- `order_items`: copies of name, unit price and quantity at order time (plus a link to the menu item, cleared if it's deleted).
- `order_events`: history of every status change (from, to, who, role, reason, when).
- `payment_events`: every processed webhook event, keyed by the provider's event id (type, order, amount, result, when).
- `riders.active_load`: orders the rider currently carries (accepted, not yet delivered or cancelled). Always between 0 and `capacity` (database check constraint).
- `offers`: every offer made (order, rider, status `PENDING`/`ACCEPTED`/`REJECTED`/`EXPIRED`/`CANCELLED`, round, distance, created, expires, answered). At most one `PENDING` offer per order (partial unique index); indexed by order and by rider + status.
- Redis: `riders:geo` (positions) and `riders:last_seen` (last ping times); see [How rider locations work](#how-rider-locations-work). The arq queue also keeps its jobs in Redis. Pub/Sub channels `rider:<id>:location` and `order:<id>:events` carry live updates (nothing stored).

---

## Testing

Test cases are documented in [`TEST_CASES.md`](TEST_CASES.md) with IDs (e.g. `U1.4` for unit, `I1.7` for integration). Each test in `tests/` references its ID. Integration tests use real Postgres and Redis from Docker Compose, because things like row locks can't be faked reliably. They run on separate test databases (see [Run the tests](#6-run-the-tests)).

**Race tests** (`tests/test_races.py`) fire many requests and worker jobs at the same moment, then check the database: every assigned order has exactly one accepted offer from its own rider, and every rider's `active_load` equals the orders they hold and never exceeds capacity.
- 20 riders near one order: 20 dispatch jobs at once make one offer; then all 20 riders try to accept it while 20 more dispatches run. One wins, the rest get `404`.
- 30 orders, 10 riders of capacity 2: two dispatch jobs per order race the riders accepting, round after round. Exactly 20 orders are assigned, every rider holds 2, and the other 10 wait without offers.
- Accept racing the offer's expiry job: either the accept wins (order assigned, no other offer) or the expiry wins (`409 OFFER_EXPIRED`, order offered to the next rider), never both.
- A payment webhook replayed 10 times at once after the order moved on, plus a new event for the same payment: duplicates and `ALREADY_PAID`, order unchanged.
- Admin cancelling while the rider accepts: always `CANCELLED`, the rider's slot is free, and no offer is left open.

**Simulator in the test suite:** a small run of the same script (8 orders, 4 riders, 600x speed, real worker) checks it still works end to end.

---

## Deployment (Render)

The app ships as one Docker image (`Dockerfile`). On start it runs `alembic upgrade head`, then uvicorn on Render's `PORT`. `render.yaml` is a Render Blueprint for the **free tier**:

| Resource | Render type | Notes |
|---|---|---|
| `tomato-api` | Web service (Docker, free) | API plus the dispatch worker in the same process (`RUN_WORKER_IN_API=true`); health check `/health` |
| `tomato-db` | Postgres (free) | `DATABASE_URL` is wired in automatically (plain `postgresql://` is converted for asyncpg) |
| `tomato-redis` | Key Value (free) | `REDIS_URL` wired in; reachable only from inside Render; `noeviction` so queue jobs and rider positions are never dropped |

Every setting is in `render.yaml`, with the same values as `.env.example` except: `EVAL_ENABLED=true` (the graders' hook), `WEBHOOK_SECRET=whsec_aiopen_r2_test`, OpenRouter's free `nvidia/nemotron-3.5-super-vl:free` as the LLM, and `RUN_WORKER_IN_API=true`. `JWT_SECRET` and `ADMIN_PASSWORD` are generated by Render (see the service's Environment tab). `OPENAI_API_KEY` (an OpenRouter key) is never in the repo: Render asks for it when the Blueprint is created.

**Deploy:**
1. Push the repo to GitHub.
2. Render dashboard → **New → Blueprint** → pick the repo → enter `OPENAI_API_KEY` (or leave it empty for templated support answers) → **Apply**.
3. When the service is live, smoke-test it:
```bash
uv run python scripts/smoke.py --base-url https://<service>.onrender.com
```
`scripts/smoke.py` takes one order through the exact public contract and prints one line per check: `/health`, `/docs`, the eval hook's response shape, the `Idempotency-Key` repeat, a refused bad signature, a signed webhook and its replay, the status changes, a location ping, the offers list shape, accept, `GET /api/orders/:id`, and the tracking stream (snapshot first, final status, then closed). The bigger check is the simulator: `scripts/simulate.py --base-url https://<service>.onrender.com --orders 50 --riders 20`.

**Run the image locally** (with Postgres and Redis from Docker Compose):
```bash
docker build -t tomato-api .
docker run -p 8011:10000 --env-file .env -e PORT=10000 \
  -e DATABASE_URL=postgresql://tomato:tomato@host.docker.internal:5432/tomato \
  -e REDIS_URL=redis://host.docker.internal:6379/0 tomato-api
```

---

## Limitations

Current known limitations (updated as modules are built):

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
