# Tomato — Build Plan & Checklist

> Working rules: see `instructions.md`. Requirements: `REQUIREMENTS.md`. Test case details: `TEST_CASES.md`.

## Decisions
- Stack: Python 3.11 + FastAPI (chosen by user).
- Deploy: Render (chosen by user).
- AI support: OpenAI-compatible API (chosen by user).
- Realtime: SSE for order tracking. WebSocket is not needed; an optional one may come later as a bonus.
- Database tables are created per module, in that module's migration (not all upfront).
- Tests use separate databases (`TEST_DATABASE_URL`, `TEST_REDIS_URL`), with a guard so they can never point at the main ones (chosen by user).
- **Auth (chosen by user):**
  - Real `POST /api/auth/register` and `POST /api/auth/login` with email + password. Every other flow (eval hook, admin seed) reuses the same account service.
  - Storage: one `users` table (email, password hash, role, name, phone) plus `restaurants` (address, lat/lng) and `riders` (capacity) profile tables sharing the user's id.
  - Register fields: restaurant gives address + lat/lng; rider gives capacity (default 2, max 5); customer gives phone. The delivery address is given per order.
  - Admins cannot self-register. One admin is created at startup from `ADMIN_EMAIL` / `ADMIN_PASSWORD` in `.env` if it doesn't exist yet.
  - Tokens: access JWT (15 min) + refresh token (30 days), both configurable in `.env`. Refresh tokens are stored hashed in Postgres, rotated on every refresh, and revoked on logout.
  - IDs are UUIDs.
  - Eval hook: actors are placed randomly within 2 km of `near`. `token` is an access token with its own longer lifetime (`EVAL_TOKEN_MINUTES`, default 24h), and each actor also gets a `refresh_token`.
- **Orders (chosen by user):**
  - Real menu: restaurants add, update (name, price, availability) and delete menu items. Anyone logged in can view a restaurant's menu.
  - Order items can be `{menu_item_id, quantity}` (price from the menu) or `{name, quantity, unit_price}` as a fallback, so unknown clients (graders) still work. Eval restaurants get a seeded menu.
  - An unavailable menu item, or one from another restaurant, rejects the whole order (`422`, listing the bad items).
  - Required on create: `restaurant_id`, `items`, `delivery {lat, lng, address}`. `total` is computed by the server.
  - `total` is a JSON number with 2 decimals (rupees), stored as NUMERIC.
  - `Idempotency-Key` header is required (`400` if missing), scoped per customer, stored on the order row and kept forever. Same key + same body returns the original order with `201`; same key + different body returns `409 IDEMPOTENCY_KEY_REUSED`.
  - `POST /api/orders` returns `201`.
  - Who moves orders forward: restaurant `PLACED→ACCEPTED→READY`; the assigned rider `READY→PICKED_UP→DELIVERED`; admin can make any legal transition.
  - Cancellation: customer only while `PLACED`; restaurant while `PLACED` or `ACCEPTED`; admin any time before `PICKED_UP`; nobody after pickup.
  - Visibility: the order's customer, restaurant, assigned rider and admins. Anyone else gets `404`.
  - `order_events` table records every status change (who, when, why). No list endpoint for now.
- **Payments (chosen by user):**
  - Signature: `X-Signature: t=<unix>,v1=<hex>`, HMAC-SHA256 of `"<t>.<raw body>"` with `WEBHOOK_SECRET`, constant-time compare. Missing or wrong signature: `401 INVALID_SIGNATURE`.
  - Timestamp must be within `WEBHOOK_TOLERANCE_SECONDS` (300 by default, set in `.env`) of server time, past or future. Otherwise `401`.
  - Idempotent by event `id`: a repeated event returns `200` and changes nothing.
  - `payment.succeeded` with an unknown `order_id`: `404 ORDER_NOT_FOUND`. `amount` different from the order `total`: `422 AMOUNT_MISMATCH`, order stays unpaid. Neither of these is stored, so the provider can retry.
  - Other event types (e.g. `payment.failed`): signature checked, event stored, `200`, nothing changes.
  - Payment for an order that is already paid (different event id) or cancelled: event stored, `200`, order unchanged. Refunds are out of scope.
  - Orders get `payment_status` (`UNPAID`/`PAID`), shown in the order JSON. `PLACED→ACCEPTED` needs `PAID` for everyone, admin included (`409 PAYMENT_REQUIRED`).
- **Rider locations (chosen by user):**
  - `POST /api/riders/:id/location` with `{lat, lng}`; other fields are accepted and ignored. Only that rider may ping (`403` for anyone else, admin included). Returns `200 {rider_id, lat, lng, online: true, last_seen}`.
  - Redis only, no history: a GEO set of positions and a sorted set of last-seen times. Each ping is also published on the Redis channel `rider:<id>:location`, which live tracking (Phase 6) listens to. No database lookup per ping.
  - Offline after `RIDER_OFFLINE_SECONDS` (60) of silence. The nearest-rider search only counts riders seen within that time, so it's exact without any background job. A cleanup that removes stale riders from Redis also exists; the worker runs it every 5 seconds.
  - Eval riders are placed randomly within `EVAL_SPREAD_METERS` of `near` and are online at creation. They go offline after 60s of silence like anyone else.
- **Dispatch (chosen by user):**
  - Queue: arq (Redis). The worker runs as its own process (`uv run arq app.worker.WorkerSettings`) or, with `RUN_WORKER_IN_API=true`, inside the API process (for Render's free tier). Either way dispatch never runs inside an HTTP request.
  - Search around the restaurant: radii from `DISPATCH_RADII_METERS` (default 3 km, then 5 km, then 8 km), nearest online rider first.
  - A rider is free if `active orders + pending offers < capacity`.
  - One rider at a time; `OFFER_TIMEOUT_SECONDS` (30) to accept, then the next rider. Riders can also reject (not in the brief), which moves on immediately.
  - Riders who already had this order in the current round are skipped. When everyone in range has been tried, a new round starts that includes them again.
  - Nobody free: retried every `DISPATCH_RETRY_SECONDS` (10) until found or cancelled. This is one scheduled job that re-dispatches every READY order with no rider and no pending offer; it also recovers from lost jobs and worker restarts, and expires overdue offers.
  - Only the rider acts on their offers; admin can also list them.
- **Live tracking (chosen by user):**
  - `GET /api/orders/:id/track` (SSE). Auth with the `Authorization` header, or `?token=` for browsers (`EventSource` can't send headers).
  - Anyone who can view the order may subscribe: its customer, restaurant, assigned rider, admin. Others get `404`.
  - ETA: straight-line distance x `ETA_ROAD_FACTOR` (1.3) / `ETA_SPEED_KMH` (20), both in `.env`. Before pickup it covers rider to restaurant plus restaurant to customer; after pickup, rider to customer. `null` until a rider is assigned (or while their position is unknown).
  - Events: `snapshot` on connect, then `status` and `location` (each with the ETA), and a heartbeat comment every `TRACK_HEARTBEAT_SECONDS` (15) when nothing else is sent.
  - On `DELIVERED`/`CANCELLED` the final `status` event is sent and the stream closes. Connecting to a finished order gives one snapshot and closes.
  - Push, not polling: status changes and rider assignment are published on the Redis channel `order:<id>:events`; locations come from the existing `rider:<id>:location` channel.
- **AI support (chosen by user):**
  - `POST /api/support/ask` with `{order_id, question, history}`. `order_id` is required. Anyone who can view the order may ask; others get `404`.
  - Multi-turn: the client sends up to `SUPPORT_MAX_HISTORY` (10) earlier messages (`user`/`assistant`, each up to 2000 chars); the question is up to 1000 chars. One order per conversation. Facts are always re-fetched by tools, never taken from history.
  - LLM: OpenAI-compatible (`OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, default gpt-4o-mini). The user adds the key; while it's empty, or if the LLM fails, templated answers built from the same tools are returned. Verified end to end against Groq (`openai/gpt-oss-120b`), which the user supplied. Deployment (user's choice): OpenRouter, `nvidia/nemotron-3.5-super-vl:free` (free, tool calling).
  - Tools take no arguments and only read the order from the request, so the model can't look at other orders.
  - Guardrail: the prompt forbids stating anything not in tool output, and the server checks the answer. If it claims a status the order hasn't reached (e.g. "delivered" while on the way) or "cancelled" when it isn't, the templated answer is used instead.
  - Response: `answer`, `answered_by` (`llm`/`fallback`), `order_id`, `status`, `eta_seconds`, `delay`, `tools_used`. The facts come from the server, not the model.
  - Delays: a time limit per stage, in `.env` (pay 10 min, restaurant accepts 5, cooking 20, finding a rider 5, pickup 10, delivery = ETA + 10). The stage over its limit gives the reason: `PAYMENT_PENDING`, `RESTAURANT_SLOW_TO_ACCEPT`, `KITCHEN_SLOW`, `NO_RIDER_AVAILABLE`, `RIDER_OFFERS_DECLINED`, `RIDER_SLOW_TO_PICKUP`, `DELIVERY_SLOW`, `RIDER_OFFLINE`; otherwise `ON_TIME`. No "rider not moving" reason (no position history).
  - Ops: admin-only `GET /api/admin/delays` lists active orders that are late right now, with reasons, computed on request (nothing stored).
- **Race tests and simulator (chosen by user):**
  - Existing race tests (I5.13 to I5.15, I3.3, I2.6, I2.14, I1.7) stay. New `tests/test_races.py` adds: 20 riders racing for one order, 30 orders for 10 capacity-2 riders with dispatches and accepts racing, accept racing the expiry job, webhook replay after the order moved on, and cancel racing accept. Each checks the invariants in the database.
  - "20 riders accepting the same offer": an offer belongs to one rider, so 19 get `404`; the real race is between dispatch jobs and accepts, which the tests cover.
  - `scripts/simulate.py`: HTTP only, against any `--base-url` (local or Render). Plays every role: eval hook, orders, signed webhook, restaurant accept/READY, riders ping every 5 s, auto-accept, ride, PICKED_UP, DELIVERED.
  - Time: real 5 s pings and real dispatch; `--speed` (default 10) speeds up rider movement and cooking; orders spread over `--ramp` (60 s). A default run takes about 5 minutes.
  - Output: console summary (delivered/stuck, READY→accepted p50/p95/max, offers, errors) and four checks (no order to two riders, no rider over capacity, server agrees on every rider, all delivered). Exit code `1` on failure.
  - A small run (8 orders, 4 riders, 600x speed, real worker) is part of the test suite.
- **Bonus (chosen by user):** built in this order, each reviewed separately: rate limiting, batching, surge. The simulator will count batched and surge orders.
  - Rate limiting: Redis fixed one-minute windows, per user from the access token (per IP without one). Separate groups: general 300/min, location pings 30/min, support ask 10/min, login/register 20/min per IP. Not limited: payment webhook, eval hook, /docs, /health. `429 RATE_LIMITED` with `Retry-After` and `X-RateLimit-*` headers. Redis down: let requests through. `RATE_LIMIT_ENABLED` switch. Plain ASGI middleware, so SSE streams pass through.
  - Batching: a rider still heading to pick up their first order may get a second if its restaurant is within `BATCH_PICKUP_METERS` (500) of the first and its drop adds at most `BATCH_MAX_DETOUR_METERS` (1500). Order of choice: a rider with a matching batch, then the nearest idle rider; busy riders without a match aren't offered.
  - Surge: at dispatch, READY orders waiting within 3 km of the restaurant ÷ free online riders within 3 km; at `SURGE_RATIO` (1.5) or more, one extra wider radius is searched. No other effects.
    - Decided: "free" means idle (online, no orders, no open offer). Measured only after the normal radii (3/5/8 km) find nobody. Surge radius 13 km (`SURGE_EXTRA_RADIUS_METERS`), same batching/idle rules. Visible as `surge: true` on the offer; the simulator counts it and gets `--rider-area` so riders can start beyond 8 km.
- Validation errors return `422` (FastAPI default) with code `VALIDATION_ERROR`.

## Proposed stack

| Concern | Choice | Why |
|---|---|---|
| Runtime / framework | Python 3.11 + FastAPI (uv for deps) | Async, Pydantic validation, OpenAPI at `/docs` out of the box |
| Validation | Pydantic v2 | One source of truth for validation + docs |
| Database | PostgreSQL via SQLAlchemy 2.0 async + asyncpg, Alembic migrations | Transactions + conditional updates for dispatch safety |
| Hot state | Redis (`redis.asyncio`): `GEO` for rider positions, ZSET for last-seen, Pub/Sub for realtime fan-out | Cheap 5s pings, nearest-rider search |
| Queue | arq (asyncio job queue on Redis) | Dispatch jobs, deferred 30s offer-timeout jobs, cron sweeper |
| Realtime | SSE `GET /api/orders/:id/track` (`sse-starlette`, fed by Redis Pub/Sub) | Simple, works through proxies, scales across instances |
| AI support | `openai` SDK with tool calling (configurable `base_url`), deterministic fallback when no key | Answers only from tool results |
| Auth | PyJWT | Role claims in token |
| Rate limiting | Redis-backed limiter middleware | Bonus |
| Tests | pytest + pytest-asyncio + httpx, real Postgres/Redis via docker-compose | Race tests need the real locks |
| Deploy | Render: web service (API) + background worker (arq) from one repo/image, Render Postgres + Render Key Value (Redis), `render.yaml` blueprint | "One deployable with clear modules" |

## Module layout

```
app/
  main.py           # FastAPI bootstrap, error handlers, rate limit, routers
  config.py         # pydantic-settings (EVAL_ENABLED, WEBHOOK_SECRET, JWT_SECRET, OPENAI_*...)
  db.py / redis.py  # engine/session, redis client
  models.py         # SQLAlchemy models
  errors.py         # AppError + single error format
  auth/             # JWT issue/verify, role dependencies
  orders/           # routes, service, state machine, idempotency
  payments/         # webhook signature verify, idempotent processing
  riders/           # location ingestion, presence, offers listing
  dispatch/         # enqueue, offer/accept logic, batching, surge
  tracking/         # SSE gateway, ETA computation, pub/sub
  support/          # /api/support/ask, LLM tools, delay classifier
  eval/             # /api/eval/actors (guarded by env flag)
  worker.py         # arq WorkerSettings: dispatch, offer_timeout, presence_sweep cron
migrations/         # Alembic
scripts/simulate.py # 200 orders + 100 moving riders
tests/              # unit + integration (dispatch races)
```

## Key design decisions

- **Error format (everywhere):** `{ "error": { "code": "ORDER_NOT_FOUND", "message": "...", "details": {...} } }`
- **Order states:** `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`, plus `CANCELLED`.
  - Cancel allowed: customer in `PLACED`; restaurant in `PLACED`/`ACCEPTED`; admin up to before `PICKED_UP`.
  - Who may transition: restaurant `PLACED→ACCEPTED`, `ACCEPTED→READY`; rider `READY→PICKED_UP`, `PICKED_UP→DELIVERED` (only the assigned rider).
  - `PLACED→ACCEPTED` is **rejected unless `payment_status = PAID`** (M6).
  - Transition enforced with a conditional `UPDATE ... WHERE id=$1 AND status=$from` so concurrent requests can't both win.
- **Idempotent order creation:** `idempotency_keys(customer_id, key, request_hash, response)` unique; same key + same body → replay the stored response; same key + different body → `409`.
- **Payments webhook:** verify `X-Signature` (`t=..,v1=..`) with HMAC-SHA256 over `"<t>.<raw body>"`, constant-time compare, reject if the timestamp is older than 5 minutes. `payment_events.id` is the primary key, so a duplicate delivery is a no-op `200`. Amount must match the order total.
- **Rider location:** `GEOADD riders:geo`, `ZADD riders:lastseen <ts>`, latest position in a hash; optionally sample to Postgres for history. A sweeper runs every 5s and sets riders silent for over 60s offline, removing them from the GEO set.
- **Dispatch (M4):**
  1. Order hits `READY`, which enqueues a `dispatch` job (never in the HTTP request).
  2. Worker runs `GEOSEARCH` within the radius, sorted by distance, filters online riders with `active_load < capacity` that haven't already been offered this order.
  3. Creates an offer (`offers` table, **partial unique index: one PENDING offer per order**) and schedules a 30s delayed `offer-timeout` job.
  4. On timeout or reject, the offer is marked `EXPIRED` and dispatch re-runs for the next rider. If nobody is free, retry with backoff.
  5. **Accept** runs in one transaction:
     - `UPDATE offers SET status='ACCEPTED' WHERE id=$1 AND rider_id=$2 AND status='PENDING' AND expires_at > now()`
     - `UPDATE riders SET active_load = active_load + 1 WHERE id=$2 AND active_load < capacity`
     - `UPDATE orders SET rider_id=$2 WHERE id=$3 AND rider_id IS NULL AND status='READY'`
     - Any zero-row update rolls back the transaction with `409`. This guarantees one rider per order and never exceeding capacity.
  6. `DELIVERED`/`CANCELLED` decrements `active_load`.
- **Tracking (M5):** The SSE stream sends an initial snapshot, then `status`, `location` and `eta` events via the Redis channel `order:<id>`. ETA is haversine distance (rider → restaurant → customer, depending on status) divided by average speed, times a surge/traffic factor, recomputed on each ping. Heartbeats every 15s.
- **AI support (M7):** Tools (bound to the asked-about order): `get_order_status`, `get_rider_location`, `get_order_timeline`, `classify_delay`. The system prompt forbids stating anything that isn't in tool output, and the server rejects answers claiming a status the order hasn't reached. Without an LLM key (or if it fails), templated answers are built from the same tools. The delay classifier is rule-based over the timeline (see the AI support decisions above) and is exposed to admins at `GET /api/admin/delays`.

---

## Checklist

### Phase 0 — Setup
- [x] Local git repo, `uv` project, ruff, pytest (public GitHub repo: still to create)
- [x] `docker-compose.yml`: Postgres + Redis
- [x] Config/env loading: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `WEBHOOK_SECRET`, `EVAL_ENABLED` (other settings are added with the module that needs them)
- [x] Alembic set up (async, reads `DATABASE_URL` from app config). Tables are added per module.
- [x] FastAPI app, global exception handlers (single error format, including Pydantic 422s), OpenAPI at `/docs`, `/health` check
- [x] Tests: U0.1 to U0.8, I0.1, I0.2 (10 passing)

### Phase 1 — Auth & actors (M1)
- [x] Tables: users, restaurants, riders, refresh_tokens (migration `16f9b44928a2`)
- [x] Register (per-role fields), login, refresh (rotation, race-safe), logout, `/me`
- [x] JWT access tokens + hashed refresh tokens; Argon2 password hashing
- [x] Roles: customer, restaurant, rider, admin; `CurrentUser` and `require_roles(...)` guards
- [x] Admin seeded at startup from `.env`
- [x] `POST /api/eval/actors` (enabled only by env flag), returns ids, tokens and capacity exactly as specified, built through the auth service
- [x] Pydantic validation on every route; errors documented in `/docs`
- [x] Tests: U1.1 to U1.9, I1.1 to I1.14 (43 passing in total)
- [ ] Ownership guards (e.g. a rider can only ping as themself): added with each module that needs them

### Phase 2 — Orders (M2)
- [x] Restaurant menus: add, edit, delete, view; eval restaurants get a seeded menu
- [x] `POST /api/orders` with `Idempotency-Key` (required), computes `total`
- [x] State machine module with legal transitions, role permissions and cancellation rules (unit tested)
- [x] `POST /api/orders/:id/status` using an atomic conditional update and writing an `order_events` row
- [x] `GET /api/orders/:id` returning `id`, `status`, `total` and rider, with ownership checks (the ETA is in the tracking stream, not in this response)
- [x] Tests U2.1–U2.7, I2.1–I2.17; README and OpenAPI docs updated

### Phase 3 — Payments (M6)
- [x] `POST /api/payments/webhook`: raw-body capture, signature check, timestamp tolerance
- [x] Idempotent by event `id`; marks the order `PAID`
- [x] Block `PLACED→ACCEPTED` until paid
- [x] Tests U3.1–U3.5, I3.1–I3.13; README and OpenAPI docs updated

### Phase 4 — Rider locations (M3)
- [x] `POST /api/riders/:id/location` writes Redis GEO, last-seen and current position
- [x] Offline after 60s silence: exact filter in the nearest-rider search, plus a cleanup function (run by the worker every 5 s)
- [x] Publish each ping on the rider's channel `rider:<id>:location` (tracking listens per rider, per user decision)
- [x] Eval riders placed near `near` and online at creation
- [x] Tests U4.1–U4.2, I4.1–I4.10; README and OpenAPI docs updated

### Phase 5 — Dispatch (M4)
- [x] arq jobs: `dispatch_order`, `expire_offer` (deferred 30s); cron: re-dispatch waiting orders (every 10s), remove offline riders (every 5s)
- [x] Nearest-available-rider selection within a radius (with expanding radius as fallback)
- [x] Offer creation + 30s expiry, then move to the next rider
- [x] `GET /api/riders/:id/offers`
- [x] `POST /api/riders/:id/offers/:offerId/accept` (transactional, race-safe), plus `/reject`
- [x] Load decrement on deliver/cancel

### Phase 6 — Live tracking (M5)
- [x] `GET /api/orders/:id/track` SSE (auth via header or `?token=`)
- [x] Snapshot, then status, location and ETA events; heartbeats
- [x] ETA service

### Phase 7 — AI support (M7)
- [x] `POST /api/support/ask` with tool-calling loop (multi-turn)
- [x] Grounding guardrails and a deterministic fallback
- [x] Delay classifier and admin endpoint

### Phase 8 — Tests & simulator (G1, G2)
- [x] Unit: state machine, signature verification, ETA, idempotency (written in earlier phases)
- [x] Integration: 20 riders racing for one order (exactly one wins); a capacity-2 rider with 5 concurrent accepts (max 2, I5.15); parallel dispatch workers on the same order; 30 orders for 10 riders; accept vs expiry; cancel vs accept; webhook replay
- [x] `scripts/simulate.py`: 200 orders, 100 riders moving with pings every 5s, auto-accept, summary stats and checks (full run: 200/200 delivered, all checks pass)

### Phase 9 — Bonus
- [x] Batching: offer a second order to a rider already carrying one if the pickup is near and the drop is roughly on route (capacity permitting); `offers.batch_with_order_id` (migration `607fde2860eb`); simulator counts batched orders
- [x] Surge: when the normal radii find nobody and waiting orders ≥ 1.5 × idle riders within 3 km of the restaurant, search up to 13 km; `offers.surge` flag (migration `2b75ed2f476f`); simulator `--rider-area` and surge count (100 orders, 30 riders over 12 km: 6 surge offers, all delivered)
- [x] Rate limiting (Redis fixed-window middleware per token/IP), with separate groups for pings, support, login/register

### Phase 10 — Docs & deploy
- Decided: Render free tier (one web service with the worker inside, free Postgres and Key Value), Docker build, migrations in the start command before uvicorn, public GitHub repo created with the gh CLI and connected to Render as a Blueprint. `OPENAI_API_KEY` is entered in Render (never in the repo); `JWT_SECRET` and `ADMIN_PASSWORD` are generated by Render.
- [x] README: architecture diagram, run locally, env vars, SSE contract, state machine, race-safety explanation, deployment
- [x] Dockerfile + `render.yaml` (free tier: web with the worker inside + Postgres + Key Value); `EVAL_ENABLED=true`, `WEBHOOK_SECRET=whsec_aiopen_r2_test`. Checked locally: image builds, migrations run on an empty database, simulator 20/20 delivered, smoke script passes, rate limiting uses `X-Forwarded-For`
- [x] `scripts/smoke.py`: one order through the exact public contract
- [x] Live demo (user request): `start.ps1` starts Postgres, Redis, migrations, the API with the worker, then `scripts/demo.py`. Decided: a browser page (map, one panel per user, hand-off log), a busy run (20 orders, 10 riders), users really registered and logged in, PowerShell. Panels are filled with each user's own token; the page only displays. No API changes.
- [x] Public GitHub repo (github.com/souvik0908/tomato), Render Blueprint deploy (https://tomato-api-m5hr.onrender.com)
- [x] Smoke test the deployed URL against the exact test-hook contract: 17/17 checks pass; simulator 30 orders / 15 riders all delivered, all checks pass; AI support answered by the LLM (OpenRouter)
- [x] Submission checklist (user request). Decided: fixed test logins (customer, restaurant with menu, rider) created at startup with one published password (`DEMO_ACCOUNTS_ENABLED`, `DEMO_PASSWORD`); the admin password stays private (Render's Environment tab). Architecture, how-it-works, data model and limitations moved from the README into `ARCHITECTURE.md` (plus a system diagram, an order sequence diagram, an ER diagram and a trade-offs table); the README keeps a summary and link. AI usage log left to the user.
