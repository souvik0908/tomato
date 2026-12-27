# Test Cases

Filled in module by module while building (see `instructions.md`). Each case references the requirement it covers.

How to run: `docker compose up -d` then `uv run pytest`.

Tests always run on separate test databases (`TEST_DATABASE_URL`, `TEST_REDIS_URL`), never the main ones. The test Postgres database is created and migrated automatically at the start of each run, and the test Redis database is emptied.

---

## Phase 0 — Setup (config, error format, health)

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U0.1 | `Settings.use_asyncpg_driver` | `postgres://u:p@h:5432/db` (Render style) | `postgresql+asyncpg://u:p@h:5432/db` | Deploy |
| U0.2 | `Settings.use_asyncpg_driver` | `postgresql://u:p@h/db` | `postgresql+asyncpg://u:p@h/db` | Deploy |
| U0.3 | `Settings.use_asyncpg_driver` | `postgresql+asyncpg://u:p@h/db` | unchanged | Deploy |
| U0.9 | `Settings()` | no environment variables and no `.env` file | fails to start with a validation error naming every missing setting | Config |
| U0.10 | `Settings()` | `JWT_SECRET=change-me` (under 32 characters) | fails to start with a validation error on `jwt_secret` only | Security |
| U0.4 | Error handler: `AppError` | route raises `AppError(404, "ORDER_NOT_FOUND", "Order not found", {"id": "x"})` | `404`, body `{"error": {"code": "ORDER_NOT_FOUND", "message": "Order not found", "details": {"id": "x"}}}` | M1 (error format) |
| U0.5 | Error handler: validation | POST body missing a required field / wrong type | `422`, `error.code = "VALIDATION_ERROR"`, `error.details.errors` lists `{field, message}` for each problem | M1 (validation, error format) |
| U0.6 | Error handler: unknown route | `GET /does-not-exist` | `404`, `error.code = "NOT_FOUND"` | M1 (error format) |
| U0.7 | Error handler: wrong method | `DELETE` on a GET-only route | `405`, `error.code = "METHOD_NOT_ALLOWED"` | M1 (error format) |
| U0.8 | Error handler: crash | route raises `RuntimeError("secret detail")` | `500`, `error.code = "INTERNAL_ERROR"`, message does **not** contain "secret detail" | M1 (error format) |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I0.1 | Health check with dependencies up | Postgres + Redis running | `GET /health` | `200`, `{"status": "ok", "database": "ok", "redis": "ok"}` | Deploy |
| I0.3 | Tests use the test Postgres DB | test run started via pytest | `SELECT current_database()` through the app's engine | equals the database in `TEST_DATABASE_URL` (e.g. `tomato_test`), never the main one | Test isolation |
| I0.5 | App logging survives migrations | test setup has run Alembic migrations | check the `app.errors` logger | not disabled (so 500 errors are still logged) | Test setup |
| I0.4 | Tests use the test Redis DB | test run started via pytest | read the app Redis client's db number | equals the db in `TEST_REDIS_URL` (e.g. `1`) | Test isolation |
| I0.2 | OpenAPI docs served | app running | `GET /docs`, `GET /openapi.json` | both `200`; openapi title is "Tomato API" | Contract (`/docs`) |

---

## Phase 1 — Auth, roles and eval hook (M1)

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U1.1 | `hash_password` / `verify_password` | hash "secret123", verify with "secret123" and "wrong" | hash is not the plain password; `True` for the right one, `False` for the wrong one | M1 |
| U1.2 | `create_access_token` / `decode_access_token` | token for (user id, "rider", 15 min) | decodes to the same id and role | M1 |
| U1.3 | `decode_access_token` | token with `exp` in the past | `AppError 401 TOKEN_EXPIRED` | M1 |
| U1.4 | `decode_access_token` | token signed with another secret; random string; correctly signed token whose `sub` isn't a UUID | `AppError 401 TOKEN_INVALID` (never a 500) | M1 |
| U1.5 | `hash_refresh_token` | same token twice; two different tokens | same hash; different hashes; hash is 64 hex chars | M1 |
| U1.6 | `random_point_near` | 500 points around (22.57, 88.36) with max 2000 m | every point is within 2000 m (by `distance_meters`) | Eval hook |
| U1.10 | `random_point_near` | latitude 90 and -90 (the poles) | `ValueError` | Geo |
| U1.7 | `distance_meters` | (0,0)→(1,0) and (0,0)→(0,1); same point twice | about 111,195 m (within 0.1%) for both; 0 for the same point | Geo |
| U1.8 | Register schema | restaurant without `lat`; rider with `capacity: 6`; password of 5 chars; bad email; `role: "admin"` | each is `422 VALIDATION_ERROR` | M1 (validation) |
| U1.9 | `require_roles` | route allowed for `rider`, called with a customer token / rider token / no token | `403 FORBIDDEN` / `200` / `401 AUTH_REQUIRED` | M1 (roles) |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I1.1 | Register each role | none | `POST /api/auth/register` as customer, restaurant, rider | `201`; body has `user` (with id, role, profile: restaurant lat/lng or rider capacity) and `access_token`, `refresh_token`, `expires_in = JWT_ACCESS_MINUTES*60` | M1 |
| I1.2 | Duplicate email (case-insensitive) | registered `A@x.com` | register again with `a@X.com` | `409 EMAIL_TAKEN`; only one user row | M1 |
| I1.3 | Login | registered user | login with right password; wrong password; unknown email | `200` with tokens; `401 INVALID_CREDENTIALS` for both failures (same message) | M1 |
| I1.4 | Who am I | registered rider | `GET /api/auth/me` with its token | `200`, same id, role `rider`, capacity shown | M1 |
| I1.5 | Protected route without valid token | none | `/me` with no header; garbage token; expired token | `401 AUTH_REQUIRED`; `401 TOKEN_INVALID`; `401 TOKEN_EXPIRED` | M1 |
| I1.6 | Refresh rotates tokens | logged-in user | refresh with token R1 → get R2; refresh with R1 again; refresh with R2 | first `200` with new tokens; reusing R1 `401 REFRESH_TOKEN_INVALID`; R2 `200` | M1 |
| I1.7 | Concurrent refresh with the same token | logged-in user | send 5 refresh requests with the same token at the same time | exactly 1 succeeds, 4 get `401` | M1 (race safety) |
| I1.8 | Logout revokes refresh token | logged-in user | logout with R1, then refresh with R1; logout again with R1 | logout `204`; refresh `401`; second logout still `204` | M1 |
| I1.9 | Admin seed | empty users table | run `ensure_admin_exists` twice; log in with `ADMIN_EMAIL`/`ADMIN_PASSWORD` | exactly one admin row; login returns role `admin` | M1 |
| I1.10 | Eval hook disabled | `EVAL_ENABLED=false` | `POST /api/eval/actors` | `404 NOT_FOUND` | Eval hook |
| I1.11 | Eval hook creates actors | `EVAL_ENABLED=true` | request 3 riders, 2 restaurants, 4 customers near (22.5726, 88.3639), capacity 2 | `200`; exactly 3/2/4 entries; riders have `id`, `token`, `capacity=2`; all have `id`, `token`; each token works on `/me` with the right role; restaurants are within `EVAL_SPREAD_METERS` of near | Eval hook (exact contract) |
| I1.12 | Eval tokens live longer | `EVAL_ENABLED=true` | decode an eval token | `exp - iat = EVAL_TOKEN_MINUTES` minutes | Eval hook |
| I1.13 | Eval hook validation | `EVAL_ENABLED=true` | negative `riders`; missing `near`; `rider_capacity: 0`; `riders` above `EVAL_MAX_ACTORS_PER_TYPE`; `near.lat = 90` | `422 VALIDATION_ERROR` | Eval hook |
| I1.14 | Eval refresh token works | `EVAL_ENABLED=true` | use an eval actor's `refresh_token` on `/api/auth/refresh` | `200` with new tokens | Eval hook |
| I1.15 | Login timing doesn't reveal emails | none | login with an unknown email (password check spied on) | `401 INVALID_CREDENTIALS`, and a full (dummy) password check still ran with the given password | M1 (security) |
| I1.16 | Admin email taken by a non-admin | a customer registered with some email | set `ADMIN_EMAIL` to that email, run `ensure_admin_exists` | raises an error naming the conflict (startup fails) | M1 |

---

## Phase 2 — Menu and orders (M2)

Setup for most integration cases: actors from the eval hook (customer, restaurant with its seeded menu, rider) and an admin token. "Assign rider" means setting `orders.rider_id` directly in the database, standing in for dispatch (built later).

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U2.1 | `check_transition` | every legal (from, to) pair with each role allowed for it | no error | M2 |
| U2.2 | `check_transition` | illegal pairs: PLACED→READY, PLACED→DELIVERED, READY→ACCEPTED, PICKED_UP→CANCELLED, DELIVERED→CANCELLED, CANCELLED→PLACED, PLACED→PLACED | `409 INVALID_TRANSITION` with `allowed_next` | M2 |
| U2.3 | `check_transition` | legal pair, wrong role: customer PLACED→ACCEPTED; customer ACCEPTED→CANCELLED; restaurant READY→CANCELLED; restaurant READY→PICKED_UP; rider PLACED→ACCEPTED | `403 FORBIDDEN` with `allowed_roles` | M2 (cancellation rules) |
| U2.4 | `hash_request` | same order with different JSON key order; same order with a different quantity | same hash; different hash | M2 (idempotency) |
| U2.5 | `can_see` | admin; the order's customer/restaurant/assigned rider; another customer/restaurant; an unassigned rider | `True` for the first four; `False` for the rest | M2 |
| U2.6 | `order_out` JSON | order with items 2 × 250.00 and 1 × 30.50 | `total` is the JSON number `530.5`; `line_total`s are `500.0` and `30.5` | Contract |
| U2.7 | `OrderCreate` validation | empty `items`; `quantity` 0 or 51; `unit_price` 0; `unit_price` 1.005; missing `delivery`; an item with both `menu_item_id` and `name` | each is `422 VALIDATION_ERROR` | M1 (validation) |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I2.1 | Order from menu items | eval actors | customer orders 2 × Biryani (250) + 1 × Lassi (60) by `menu_item_id` | `201`; status `PLACED`; `total = 560.0`; item names/prices from the menu; one `order_events` row (→PLACED) | M2, contract |
| I2.2 | Free-form and mixed items | eval actors | order 1 menu item + 1 free-form `{name, quantity: 2, unit_price: 30.5}` | `201`; `total = 250 + 61 = 311.0`; free-form item has `menu_item_id: null` | M2 |
| I2.3 | Idempotent replay | eval actors | POST the same body twice with the same key | both `201` with the same order id; second has `Idempotent-Replayed: true`; one order row | M2 (idempotency) |
| I2.4 | Key reused for a different body | order created with key K | POST a different body with key K | `409 IDEMPOTENCY_KEY_REUSED` with the original `order_id` | M2 |
| I2.5 | Keys are per customer | two customers | both use the same key | two different orders | M2 |
| I2.6 | Concurrent retries | eval actors | 10 identical POSTs with the same key at the same time | all `201` with the same order id; exactly one order row | M2 (race safety) |
| I2.7 | Missing key | eval actors | POST without `Idempotency-Key`; with an empty one | `400 IDEMPOTENCY_KEY_REQUIRED` | M2 |
| I2.8 | Only customers order | eval actors | restaurant and rider try to POST an order | `403 FORBIDDEN` | M1 (roles) |
| I2.9 | Bad restaurant or items | eval actors, 2 restaurants | unknown `restaurant_id`; a menu item of restaurant B in an order for A; an item switched off | `404 RESTAURANT_NOT_FOUND`; `422 ITEM_NOT_IN_RESTAURANT`; `422 ITEM_UNAVAILABLE` (details list the ids); no order rows created | M2 |
| I2.10 | Who can view an order | order placed | GET as its customer, its restaurant, admin, assigned rider; as another customer, another restaurant, an unassigned rider | `200` for the first four; `404 ORDER_NOT_FOUND` for the rest | M2 |
| I2.11 | Full lifecycle | order placed, rider assigned after READY | restaurant → ACCEPTED → READY; rider → PICKED_UP → DELIVERED | each step `200` with the new status; 5 events in order (→PLACED, PLACED→ACCEPTED, ACCEPTED→READY, READY→PICKED_UP, PICKED_UP→DELIVERED) with the right actor | M2 |
| I2.12 | Cancellation rules | orders in various states | customer cancels PLACED (with reason); customer cancels ACCEPTED; restaurant cancels ACCEPTED; admin cancels READY; admin cancels PICKED_UP | `200` + `cancel_reason` stored; `403`; `200`; `200`; `409 INVALID_TRANSITION` | M2 |
| I2.13 | Illegal transitions | order placed | restaurant PLACED→READY; any change on a DELIVERED or CANCELLED order | `409 INVALID_TRANSITION` | M2 |
| I2.14 | Concurrent status change | order placed | restaurant sends PLACED→ACCEPTED twice at the same time | exactly one `200`, the other `409`; exactly one PLACED→ACCEPTED event | M2 (race safety) |
| I2.15 | Menu management | restaurant | add item; view menu; update price + switch off; delete; another restaurant updates it; customer adds an item | `201`; listed; updated; `204` then gone; `404 MENU_ITEM_NOT_FOUND`; `403` | Menu |
| I2.16 | Past orders keep their price | order with a menu item | restaurant changes the price, then deletes the item | the old order still shows the original name and price | Menu |
| I2.17 | Eval restaurants have a menu | `EVAL_ENABLED=true` | create 1 restaurant via the eval hook | response has `menu` with 3 items; `GET /api/restaurants/{id}/menu` lists the same 3 | Eval hook |

Since Phase 3, tests that accept an order first pay for it through the signed webhook (helper `pay`).

---

## Phase 3 — Payments (M6)

"Signed" below means the test builds `X-Signature` exactly as the brief describes, with `WEBHOOK_SECRET`.

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U3.1 | `sign` | secret, timestamp, body | equals HMAC-SHA256 hex of `"<t>.<body>"` computed independently | M6 |
| U3.2 | `verify_signature` | valid header; valid header with spaces after commas; two `v1` values where only the second is right | passes | M6 |
| U3.3 | `verify_signature` | no header; `"abc"`; `t=abc,v1=..`; only `t=`; only `v1=` | `401 INVALID_SIGNATURE` | M6 |
| U3.4 | `verify_signature` | signed with a different secret; body changed by one byte; timestamp in header changed | `401 INVALID_SIGNATURE` | M6 |
| U3.5 | `verify_signature` | timestamp exactly `tolerance` seconds old; `tolerance + 1` seconds old; `tolerance + 1` seconds in the future | passes; `401`; `401` | M6 (replay window) |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I3.1 | Payment succeeds | order placed (total 250) | signed `payment.succeeded` with `amount: 250` (an integer) | `200 {received: true, duplicate: false, result: "PAID"}`; order shows `payment_status: PAID`; one `payment_events` row | M6, contract |
| I3.2 | Same event re-delivered | I3.1 done | send the identical event again | `200`, `duplicate: true`, `result: PAID`; still one row | M6 (idempotency) |
| I3.3 | Same event, concurrently | order placed | 10 identical signed events at the same time | all `200`; exactly one has `duplicate: false`; one row; order `PAID` | M6 (race safety) |
| I3.4 | Bad signature | order placed | no header; wrong secret; body changed after signing; unsigned JSON of the wrong shape | `401 INVALID_SIGNATURE` (signature is checked before the body's shape); order still `UNPAID`; nothing stored | M6 |
| I3.5 | Old timestamp | order placed | event signed 10 minutes ago | `401 INVALID_SIGNATURE` | M6 (replay) |
| I3.6 | Unknown order | none | signed payment for a random order id | `404 ORDER_NOT_FOUND`; nothing stored | M6 |
| I3.7 | Wrong amount | order placed (total 250) | `amount: 200`; then the same event id with `amount: 250` | `422 AMOUNT_MISMATCH` with `expected`/`received`, order `UNPAID`; then `200 PAID` (the rejected event wasn't stored) | M6 |
| I3.8 | Other event type | order placed | signed `payment.failed` for the order; send it again | `200 result: IGNORED`, order `UNPAID`; then `duplicate: true` | M6 |
| I3.9 | Second payment, new event id | order paid | another `payment.succeeded` with a new id | `200 result: ALREADY_PAID`; stored | M6 |
| I3.10 | Payment for a cancelled order | order cancelled by the customer | signed payment | `200 result: ORDER_CANCELLED`; order stays `CANCELLED` and `UNPAID` | M6 |
| I3.11 | Malformed data | order placed | `payment.succeeded` without `amount`; with `order_id: "abc"` | `422 VALIDATION_ERROR` naming `body.data.amount` / `body.data.order_id` | M1 (validation) |
| I3.12 | Accept only after payment | order placed | restaurant accepts; admin accepts; pay; restaurant accepts | `409 PAYMENT_REQUIRED` twice; then `200 ACCEPTED` | M6 |
| I3.13 | New orders are unpaid | none | place an order | `payment_status: UNPAID` | M6 |

---

## Phase 4 — Rider locations (M3)

Redis is shared by all tests in a run, so location tests use a random, far-away spot each time to avoid seeing other tests' riders. Times are passed in (`now=...`) instead of waiting 60 real seconds.

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U4.1 | `LocationPing` validation | `lat` 85.06 / -85.06; `lng` 181; missing `lng`; extra fields `heading`, `speed` | first four rejected; extra fields accepted and dropped | M1 (validation), M3 |
| U4.2 | `random_point_near` | point at `lng` 179.999 with a 5 km spread, 200 times | every `lng` stays within -180..180 | Eval hook |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I4.1 | Rider sends location | eval rider | `POST /api/riders/{own id}/location` | `200 {rider_id, lat, lng, online: true, last_seen}`; Redis holds the position and last-seen time | M3 |
| I4.2 | Only the rider themself | 2 eval riders, customer, restaurant, admin | rider pings for the other rider's id; customer/restaurant/admin ping; no token | `403 FORBIDDEN` for all four; `401 AUTH_REQUIRED` | M1 (roles) |
| I4.3 | Body validation | eval rider | `lat: 95`; missing `lng`; valid body with extra `heading` | `422`; `422`; `200` | M1 (validation) |
| I4.4 | Nearest online riders | riders at 100 m, 500 m and 3 km from a point | search 1 km around the point | the 100 m and 500 m riders, nearest first, with distances close to 100 and 500 | M3, M4 prep |
| I4.5 | Offline after 60 s of silence | riders last seen 60 s and 61 s ago | search | the 60 s rider is included, the 61 s one isn't | M3 |
| I4.6 | A new ping brings a rider back | rider last seen 61 s ago | rider pings again; search | found | M3 |
| I4.7 | Cleanup of offline riders | one stale rider, one fresh rider | `remove_offline_riders` | returns only the stale rider; it's gone from both Redis sets; the fresh one stays | M3 |
| I4.8 | Pings are broadcast | subscribed to `rider:<id>:location` | rider pings | a message with `rider_id`, `lat`, `lng`, `at` arrives | M5 prep |
| I4.9 | Latest position wins | rider | ping at A, then at B | Redis position is B | M3 |
| I4.10 | Eval riders are online near `near` | `EVAL_ENABLED=true` | create 5 riders near a random spot | each response rider has `lat`/`lng` within `EVAL_SPREAD_METERS`; all 5 found by the online search around `near` | Eval hook, M3 |

---

## Phase 5 — Dispatch (M4)

Setup for most cases: eval actors near a random spot, every rider placed at an exact distance north of the restaurant, and an order that is paid, accepted and READY. Dispatch jobs are run by calling the job function directly (as the worker would), except in I5.17, which runs a real worker.

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U5.1 | `Settings` | `DISPATCH_RETRY_SECONDS` = 7; = 10 | 7 rejected (must divide 60); 10 accepted | Config |
| U5.2 | `every` | 10; 5 | `{0,10,...,50}`; 12 values | Worker schedule |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I5.1 | READY queues a dispatch | order ACCEPTED | restaurant marks READY | a `dispatch:<order id>` job is queued; no offer exists yet (nothing ran in the request) | M4 (queue-driven) |
| I5.2 | Nearest free rider gets the offer | riders at 300 m, 1 km, 2.5 km | dispatch | only the 300 m rider has an offer; `GET /offers` shows `offer_id` + `order_id`, `expires_at` ≈ now + 30 s; an `expire:<offer id>` job is queued | M4, contract |
| I5.3 | Widening radius | one rider at 4 km (outside 3 km) | dispatch | that rider is offered; with the only rider at 9 km, nobody is | M4 |
| I5.4 | Offline riders skipped | nearest rider silent for 61 s | dispatch | the next rider is offered | M3, M4 |
| I5.5 | Busy riders skipped | nearest rider (capacity 1) has a pending offer for another order; another test with the nearest at full `active_load` | dispatch | the next rider is offered | M4 (capacity) |
| I5.6 | Accept and deliver | offer to rider | accept; pick up; deliver | `200 ACCEPTED`; order has `rider_id`; `active_load` 1; offer gone from the list; after delivery `active_load` 0 | M4 |
| I5.7 | Offer expires | offer to nearest rider | make the offer overdue; accept; run `expire_offer` | `409 OFFER_EXPIRED`; offer `EXPIRED`; next rider offered | M4 (30 s) |
| I5.8 | Reject | riders A (nearest), B | A rejects; run dispatch | `200 REJECTED`; dispatch queued; B is offered (not A again) | M4 |
| I5.9 | New round | one rider | rider rejects; dispatch | the same rider gets a new offer in round 2 | M4 |
| I5.10 | Nobody free, then a rider appears | no rider within 8 km | dispatch; a rider comes online; run `redispatch_waiting_orders`; dispatch | no offer; the order is queued again; the rider is offered | M4 (retry) |
| I5.11 | Who can see and act | riders A, B, customer, admin | B accepts A's offer via A's path; via B's own path; customer lists A's offers; admin lists them; B lists A's | `403`; `404 OFFER_NOT_FOUND`; `403`; `200`; `403` | M1 (roles) |
| I5.12 | Answering twice | accepted offer | accept again; reject | `409 OFFER_NOT_PENDING` twice | M4 |
| I5.13 | Parallel dispatch of one order | 3 free riders | 10 dispatch runs at the same time | exactly one pending offer for the order | M4 (race safety) |
| I5.14 | Parallel accepts of one offer | offer to rider | 10 accepts at the same time | exactly one `200`; `active_load` 1; order has that rider | M4 (race safety) |
| I5.15 | Capacity under parallel accepts | capacity-2 rider with 5 pending offers (inserted directly) for 5 READY orders | accept all 5 at the same time | exactly 2 succeed, 3 get `409 RIDER_AT_CAPACITY` (their offers `CANCELLED`); `active_load` 2 | M4 (never over capacity) |
| I5.16 | Cancelling | (a) order with a pending offer; (b) order assigned to a rider | (a) admin cancels, rider accepts; (b) admin cancels | (a) offer `CANCELLED`, gone from the list, accept `409`; (b) `active_load` back to 0 | M4 |
| I5.17 | Real worker end to end | rider near the restaurant | mark READY; run a worker in the background | within a few seconds the rider has an offer | M4 (queue) |
| I5.18 | Lost expiry job | pending offer past `expires_at`, no job ran | `redispatch_waiting_orders` | the offer is `EXPIRED` and the order is queued for dispatch | M4 (recovery) |
| I5.19 | Unknown ids in Redis | a position in Redis for an id that isn't a rider, nearest to the restaurant | dispatch | the real rider is offered | M4 |

---

## Phase 6 — Live tracking (M5)

Setup for most cases: eval actors near a random spot; rider 0 online 500 m south of the restaurant, rider 1 far away; a paid order delivered 2 km north of the restaurant. Live streams are read from a real uvicorn server started inside the test process (the in-process test client waits for the whole response, which never ends). Unit tests use `ETA_SPEED_KMH=20`, `ETA_ROAD_FACTOR=1.3`.

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U6.1 | `travel_seconds` | 1000 m; 0 m | 234 s (1300 m at 5.56 m/s); 0 | ETA |
| U6.2 | `eta_seconds` | READY, rider 1 km from the restaurant | time for rider→restaurant + restaurant→customer | ETA before pickup |
| U6.3 | `eta_seconds` | PICKED_UP | time for rider→customer | ETA after pickup |
| U6.4 | `eta_seconds` | no rider position; PLACED / ACCEPTED / DELIVERED / CANCELLED | `None` | ETA |
| U6.5 | `sse` | event + dict with an enum value | `event: ...\ndata: <json>\n\n`; enum sent as its string | SSE format |
| U6.6 | `is_old_news` | duplicate; lower status; same status without the known rider; newer status; rider assigned; cancelled | old, old, old, new, new, new | Ordering |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I6.1 | Token required | placed order | track with no token; with `?token=nonsense` | `401 AUTH_REQUIRED`; `401 TOKEN_INVALID` | M1 |
| I6.2 | Token in the URL | placed order | track with `?token=<customer token>` | `200 text/event-stream`, `snapshot` first | M5 (browser EventSource) |
| I6.3 | Who may track | placed order; another customer | stranger; unassigned rider; restaurant; admin | `404 ORDER_NOT_FOUND`; `404`; snapshot; snapshot | M1, M5 |
| I6.4 | Snapshot before a rider | placed order | track | `{status: PLACED, rider_id: null, rider_location: null, eta_seconds: null}` | M5 |
| I6.5 | Snapshot with a rider | rider 0 accepted | track | READY, that rider, their last position, ETA ≈ rider→restaurant→customer (±1 s) | M5 |
| I6.6 | Finished order | cancelled order | track | one `snapshot` (CANCELLED), then the stream closes | M5 |
| I6.7 | Status pushed | placed order, stream open | restaurant accepts | `status` event ACCEPTED, ETA null | M5 |
| I6.8 | Assignment then movement | stream open on a placed order | ACCEPTED, READY, dispatch, rider accepts; rider pings 300 m then 100 m from the restaurant | `status` ACCEPTED, READY, READY+rider (with ETA); two `location` events with exact positions and ETAs, the second ETA smaller | M4, M5 |
| I6.9 | ETA after pickup | assigned order | rider pings at the restaurant, picks up, pings halfway | `status` PICKED_UP with ETA rider→customer; `location` ETA exact and smaller | M5 |
| I6.10 | Delivery ends the stream | picked-up order, stream open | rider delivers | `status` DELIVERED (ETA null), then the server closes the stream | M5 |
| I6.11 | Heartbeat | `TRACK_HEARTBEAT_SECONDS=1`, stream open | wait | a `: heartbeat` comment after about 1 s (not immediately) | M5 (keep-alive) |
| I6.12 | Only this order's rider | assigned order, stream open | rider 1 pings; rider 0 pings | the next event is rider 0's location | M5 |
| I6.13 | Old updates skipped | ACCEPTED order, stream open | publish stale PLACED and duplicate ACCEPTED, then restaurant marks READY | the next event is READY | M5 (ordering) |
| I6.14 | Disconnect cleans up | stream open | close it | the order channel's subscriber count goes from 1 to 0 | Scalability |

---

## Phase 7 — AI support and delays (M7)

No test ever calls a real LLM: an autouse fixture empties `OPENAI_API_KEY` and makes any LLM call fail the test. LLM tests install a scripted fake model that plays back replies (tool calls, then text) and records what it was sent. Delay tests make orders "old" by moving their timestamps back. Unit tests use the default limits (pay 10, accept 5, cooking 20, rider 5, pickup 10 min, delivery ETA + 10).

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U7.1 | `classify` | each stage (unpaid, paid, ACCEPTED, READY without/with rider) one minute under and over its limit | `ON_TIME`, then `PAYMENT_PENDING` / `RESTAURANT_SLOW_TO_ACCEPT` / `KITCHEN_SLOW` / `NO_RIDER_AVAILABLE` / `RIDER_SLOW_TO_PICKUP`, with stage, minutes and limit | M7 (delays) |
| U7.2 | `classify` | READY, no rider, 2 declined offers, over the limit | `RIDER_OFFERS_DECLINED` | M7 |
| U7.3 | `classify` | PICKED_UP, 2 km trip | limit = travel time + 10 min; just under on time, just over `DELIVERY_SLOW` | M7 |
| U7.4 | `classify` | READY with rider / PICKED_UP, rider offline; late vs within the limit | `RIDER_OFFLINE`; `ON_TIME` | M7 |
| U7.5 | `classify` | paid 2 min ago after an hour unpaid; rider accepted 3 min ago after 30 min READY; DELIVERED/CANCELLED | clocks of 2 and 3 min; finished orders not classified | M7 |
| U7.6 | `invents_status` | 22 sentences against real statuses, e.g. "has been delivered" while PICKED_UP, "will be delivered", "hasn't picked it up", "has picked up" while READY, "Once it's ready, a rider will be assigned" while ACCEPTED (a real model answer), "It's ready, so once a rider arrives..." while ACCEPTED | only claims of an unreached status (or a false cancellation) are flagged; future, conditional ("once/when/after/if/until/before..."), negated and past-stage sentences pass; a claim next to a condition is still flagged | M7 (never invent) |
| U7.7 | `fallback_answer` | "Where is my order?" / "Why is it so late??" / on-time order | status sentence; reason sentence + `classify_delay` used; "No delays so far." | M7 |
| U7.8 | `AskRequest` | question 1001 chars or blank; 11 history messages; a `system` role in history; a 2001-char message | all rejected; 10 messages accepted; question trimmed | Validation, prompt injection |
| U7.9 | `llm.chat` | fake HTTP API returning a tool call, then text | request to `<base>/chat/completions` with model, temperature 0, messages, 4 tools; tool calls and text read back | LLM wrapper |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I7.1 | Who may ask | paid order; another customer | no token; stranger; unassigned rider; unknown order; customer, restaurant, admin | `401`; `404 ORDER_NOT_FOUND` ×3; `200` ×3 | M1, M7 |
| I7.2 | Templated answer | ACCEPTED order, no LLM key | "Where is my order?" | `fallback`, status ACCEPTED, "... is preparing your order.", tools `get_order_status`+`get_rider_location`, delay `ON_TIME`/cooking/limit 20 | M7 |
| I7.3 | Why late, templated | unpaid order placed 15 min ago | "Why is it late?" | delay late `PAYMENT_PENDING`; answer starts with the payment sentence; `classify_delay` used | M7 |
| I7.4 | ETA in the answer | rider accepted | ask | status READY, `eta_seconds` > 0, answer gives the same minutes | M5, M7 |
| I7.5 | LLM through tools | PICKED_UP order, fake model: 2 tool calls then text | ask | `llm`, the model's text, `tools_used` in order; the model received the real status, order id and ETA in tool results; system prompt names the role | M7 (tool calls) |
| I7.6 | Invented status replaced | ACCEPTED order; fake model says "has been delivered" | ask | `fallback`, templated answer, status ACCEPTED | M7 (never invent) |
| I7.7 | LLM failure | fake model raises a timeout | ask | `200`, `fallback` | M7 |
| I7.8 | Endless tool calls | `SUPPORT_MAX_TOOL_ROUNDS=3`; model only calls tools | ask | model called exactly 3 times; `fallback` | M7 |
| I7.9 | Conversation | 2 history messages; model calls `classify_delay` and an unknown tool | ask "And is it late?"; then 11 history messages | model got system, history (in order), question; unknown tool gets an error result; only real tools listed; 11 messages `422` | M7 (multi-turn) |
| I7.10 | Admin delays | unpaid 12 min; ACCEPTED 40 min; on time; delivered long ago | `GET /api/admin/delays`; `?reason=KITCHEN_SLOW`; `?limit=1` | the two late ones with reasons, most overdue first; on-time and finished not listed; filter and limit work | M7 (ops) |
| I7.11 | Rider reasons | READY, rider rejected, 8 min; rider assigned 15 min ago and offline | list | `RIDER_OFFERS_DECLINED`; `RIDER_OFFLINE` with the rider id | M7 |
| I7.12 | Admin only | customer, restaurant, no token, bad params | list | `403`, `403`, `401`; `reason=BORED`, `limit=0`, `limit=501` → `422` | M1 |

---

## Phase 8 — Race tests and simulator (G1, G2)

Unit tests for the state machine, signatures, ETA and idempotency were written in earlier phases, as were the first race tests (I1.7, I2.6, I2.14, I3.3, I5.13 to I5.15). The tests below add bigger races. After each race they check, in the database: every assigned order has exactly one `ACCEPTED` offer, from its own rider; every rider's `active_load` equals the orders they hold and is at most their capacity.

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I8.1 | 20 riders, one order | 20 riders 100 m to 2 km away, READY order | 20 dispatches at once; then all 20 riders accept the offer while 20 more dispatches run | one offer only; one `200`, 19 `404`; order has the offer's rider; total load 1; no new offers | M4 (never two riders) |
| I8.2 | More orders than room | 10 riders, capacity 2; 30 READY orders | each round: 2 dispatches per order and every rider accepting every offer, all at once; until 20 assigned | invariants after every round; 20 assigned, every rider load 2; further dispatches make no offers | M4 (capacity) |
| I8.3 | Accept vs expiry | 8 rounds, 2 riders each; offer expiring in 50 ms | accept at 0 to 60 ms, expiry job at 55 to 65 ms, together | accepted: order has the rider, only that offer; or `409 OFFER_EXPIRED`: offer `EXPIRED`, no rider, load 0, next rider offered | M4 (30 s timeout) |
| I8.4 | Webhook replay later | paid order moved to READY | same event 10 times at once; then a new event for the same order | all `200` duplicate `PAID`; then `ALREADY_PAID`; order still READY and PAID | M6 (idempotent) |
| I8.5 | Cancel vs accept | 5 rounds; READY order offered to a rider | rider accepts while admin cancels, at once | always `CANCELLED`; rider load 0; accept `200` or `409` (`OFFER_NOT_PENDING`/`ORDER_UNAVAILABLE`); no pending offer | M2, M4 |
| I8.6 | Simulator, small | in-process app, real worker | `simulate()` with 8 orders, 4 riders, capacity 2, 600x speed | no errors; 8 placed and delivered; 8 assignment times; all checks pass | G2 |

The full simulator run (200 orders, 100 riders) is run by hand; see README "Simulator".

---

## Phase 9 — Bonus: rate limiting, batching, surge

Rate limiting stays on in every test (an autouse fixture sets limits no test reaches), so every request, including live tracking streams, passes through the middleware. Rate limit tests lower the limits and use fresh users or their own client IP; if a minute is about to end, they wait for the next one.

### Unit test cases

| ID | Function | Input | Expected | Covers |
|---|---|---|---|---|
| U9.1 | `rule_for` | login, register, refresh, ping, offers, support ask, admin, orders, track, webhook, eval, /health, /docs, /openapi.json | `auth` (per IP) / `pings` / `support` / `general`; webhook, eval and non-`/api` paths not limited | Rate limiting |
| U9.2 | `caller` | valid token in header; in `?token=`; none; bad token; expired token; valid token on an auth rule; no client | `user:<id>` twice, then `ip:<address>` ×4, `ip:unknown` | Rate limiting |
| U9.3 | `detour_meters` | rider 300 m before restaurant R, customer 1 at 1 km; customer 2 at the same spot / 200 m further / 3 km the other way; restaurant 2 400 m on with customer 2 before customer 1 | 0; 200; 4000 (best drop order); 0 | Batching |
| U9.4 | `Surge.surging` | waiting/free: 0/0, 1/0, 2/2, 3/2, 4/3, 5/3 | False, True, False, True, False, True (needs waiting > 0 and waiting ≥ 1.5 × free) | Surge |

### Integration test cases

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I9.1 | General limit per user | general 3/min; two customers | 4 requests by the first, 1 by the second | `X-RateLimit-Remaining` 2, 1, 0; 4th `429 RATE_LIMITED` with `Retry-After` 1..60 and details; second user unaffected | Rate limiting |
| I9.2 | Separate groups | pings 2/min, general 100 | 3 pings, then `GET /api/auth/me` | `200, 200, 429`; `/me` still `200` with limit 100 | Rate limiting |
| I9.3 | Login per IP | auth 2/min; two client IPs | 2 wrong logins, then a third with another email and a valid token; other IP | `401, 401, 429` (group auth); other IP `401` | Rate limiting |
| I9.4 | No token: by IP | general 2/min; new IP | 2 requests without a token, 1 with a bad token | `401, 401`, then `429` | Rate limiting |
| I9.5 | Not limited | general 1, auth 1 | webhook, eval hook, /health, /openapi.json, 3 times each | never `429`, no rate limit headers | Test hooks |
| I9.6 | Redis down | general 1; Redis calls raise | 3 requests | all go through, no rate limit headers | Fail open |
| I9.7 | Switched off | `RATE_LIMIT_ENABLED=false`, general 1 | 3 requests | no `429`, no headers | Config |

Batching tests use the default limits (500 m pickup, 1.5 km detour) and one layout: rider A 300 m before restaurant R holding order 1 (READY, not picked up, customer 1 km past R); idle rider B 100 m past R (nearer).

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I9.8 | Batch rider first | order 2 from R, customer 1.2 km past R | dispatch; A lists offers; A accepts | offer to A (not nearer B) with `batch_with_order_id` = order 1, also in the list; A load 2 | Batching |
| I9.9 | Detour too big | order 2's customer 3 km the other way | dispatch | offer to B, not batched | Batching |
| I9.10 | Restaurants too far apart | order 2 from a restaurant 800 m from R | dispatch | offer to B | Batching |
| I9.11 | Already picked up | A marks order 1 PICKED_UP | dispatch order 2 | offer to B | Batching |
| I9.12 | Busy, no match | B offline; order 2 with a big detour | dispatch; then with batching off | nobody (`None`); then A (nearest with room), not batched | Batching, config |
| I9.13 | Open offer | only A online; A has an unanswered offer for order 1 | dispatch order 2; A accepts order 1; dispatch again | nobody; then a batched offer to A | Batching |
| I9.14 | Batch rider offline | A silent for 2 min | dispatch order 2 | offer to B | Batching |

Surge tests use the default settings (3 km area, ratio 1.5, 13 km surge radius). I5.3 and I5.10 switch surge off, since they check that a rider 9 km away isn't reached by the normal radii.

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I9.15 | Far rider via surge | one rider 10 km from the restaurant, nobody nearer | dispatch | offer to that rider with `surge: true` (also in the offers list) | Surge |
| I9.16 | No surge when riders are near | a near rider and a far one (10 km); near rider rejects the first offer | dispatch round 2; then with surge off | offer goes back to the near rider, not surge; with surge off the far rider is never asked | Surge, config |
| I9.17 | Beyond the surge radius | one rider 15 km away | dispatch | nobody (`None`) | Surge |
| I9.18 | Counting | within 3 km: 3 READY unassigned orders, 2 idle riders, a busy rider, a rider with an open offer, an offline rider, an order with a rider; outside: an idle rider 5 km away, an order 4 km away | `measure_surge` | waiting 3, free 2, surging | Surge |

## Phase 10 — Deploy

These are run by hand against a running server (local Docker image, then the Render URL), not in `pytest`.

| ID | Check | How | Expected |
|---|---|---|---|
| D10.1 | Image starts on an empty database | `docker run` the image against a new database | all migrations run, then uvicorn; `/health` ok |
| D10.2 | Public contract | `scripts/smoke.py --base-url <url>` | every line `[PASS]`: health, docs, eval hook shape, Idempotency-Key repeat, bad signature refused, signed webhook and replay, status changes, ping, offers list shape, accept, order shows the rider, tracking stream snapshot to final status then closed |
| D10.3 | End to end under load | `scripts/simulate.py --base-url <url>` (20 orders, 10 riders locally) | all delivered, all four checks pass |
| D10.4 | Client IP behind the proxy | 21 logins with `X-Forwarded-For: A`, then one with `B` | 21st from A `429`; B `401` |

| ID | Scenario | Setup | Steps | Expected | Covers |
|---|---|---|---|---|---|
| I10.1 | Live demo, small | in-process app, real worker, admin exists | `Demo` with 6 orders, 3 riders, 2 restaurants, 2 customers; refresh the panels; GET `/` and `/state` of the page app | no errors, all 6 delivered, all checks pass; page served; panels for 2 customers, 1 restaurant, 2 riders, admin; customers' panels hold all 6 orders, all DELIVERED as seen with their tokens; admin note starts `DELIVERED 6` with no unnumbered orders; log has registration, admin login, order, webhook, ACCEPTED, READY, offer, pickup and delivery | Demo |
| I10.2 | Test logins | demo accounts deleted; `DEMO_PASSWORD` set | run `ensure_demo_accounts` twice; log in as each; GET the restaurant's menu | exactly 3 accounts (second run adds nothing); each logs in with `DEMO_PASSWORD`; roles customer, restaurant, rider; menu has Chicken Biryani, Paneer Roll, Mango Lassi | Test logins |
