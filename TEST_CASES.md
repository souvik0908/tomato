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
