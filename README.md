# Tomato — Food Delivery Backend

Backend for a food delivery service handling about 50,000 orders a day in one city. When food is ready, the nearest free rider is offered the order. One order never goes to two riders, a rider never carries more than their capacity, and customers watch the rider move live with an ETA.

The full brief is in [`REQUIREMENTS.md`](REQUIREMENTS.md), and the build plan and checklist are in [`PLAN.md`](PLAN.md).

> **Status:** Phase 0 (setup) and Phase 1 (auth, roles, eval hook) are done. The other features are added module by module; see [Feature status](#feature-status).

---

## Feature status

| Area | Requirement | Status |
|---|---|---|
| Project setup, error format, `/docs`, health check | — | Done |
| Auth: register, login, refresh, logout, roles (JWT), validation | M1 | Done |
| Eval test hook `POST /api/eval/actors` | Test hook | Done |
| Order state machine, idempotent creation | M2 | Not started |
| Payment webhook (signed, idempotent) | M6 | Not started |
| Rider location pings, offline after 60s | M3 | Not started |
| Queue-driven dispatch, 30s offers, race safety | M4 | Not started |
| Live tracking over SSE with ETA | M5 | Not started |
| AI support + delay classification | M7 | Not started |
| Dispatch race tests, simulator | G1, G2 | Not started |
| Batching, surge, rate limiting | Bonus | Not started |

---

## Tech stack

- **Python 3.11+** with **FastAPI** (API + OpenAPI docs) and **Pydantic** (validation)
- **PostgreSQL** via SQLAlchemy (async) and **Alembic** migrations: accounts, orders, offers, payments
- **Redis**: rider locations, presence, and realtime messages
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
  "riders":      [{ "id": "...", "token": "eyJ...", "refresh_token": "...", "capacity": 2 }],
  "restaurants": [{ "id": "...", "token": "eyJ...", "refresh_token": "..." }],
  "customers":   [{ "id": "...", "token": "eyJ...", "refresh_token": "..." }]
}
```
- Actors are real accounts, created through the same code as `/api/auth/register`.
- `token` is an access token valid for `EVAL_TOKEN_MINUTES` (24 hours by default), so long test runs don't hit expiry.
- Restaurants are placed randomly within `EVAL_SPREAD_METERS` (2 km by default) of `near`.
- At most `EVAL_MAX_ACTORS_PER_TYPE` (200 by default) of each type per request.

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
| 401 | `AUTH_REQUIRED` | No `Authorization` header on a protected endpoint |
| 401 | `TOKEN_INVALID` | Access token is malformed or has a bad signature |
| 401 | `TOKEN_EXPIRED` | Access token has expired (use `/api/auth/refresh`) |
| 401 | `INVALID_CREDENTIALS` | Wrong email or password |
| 401 | `REFRESH_TOKEN_INVALID` | Refresh token is unknown, already used, revoked or expired |
| 403 | `FORBIDDEN` | Your role isn't allowed to do this |
| 404 | `NOT_FOUND` | Unknown route (or eval hook disabled) |
| 404 | `USER_NOT_FOUND` | The account behind a token no longer exists |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method for a route |
| 409 | `EMAIL_TAKEN` | An account with this email already exists |
| 422 | `VALIDATION_ERROR` | Request body, query or path is invalid (`details.errors` lists each field) |
| 500 | `INTERNAL_ERROR` | Unexpected server error (internal details are never exposed) |
| 503 | `SERVICE_UNAVAILABLE` | Health check: Postgres or Redis unreachable |

### Endpoints available now
| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/api/auth/register` | Public | Register a customer, restaurant or rider |
| POST | `/api/auth/login` | Public | Log in with email + password |
| POST | `/api/auth/refresh` | Public (refresh token) | Get a new access + refresh token |
| POST | `/api/auth/logout` | Public (refresh token) | Revoke a refresh token |
| GET | `/api/auth/me` | Any role | The logged-in account |
| POST | `/api/eval/actors` | Public, test-only | Create test actors (needs `EVAL_ENABLED=true`) |
| GET | `/health` | Public | Checks Postgres and Redis |
| GET | `/docs` | Public | OpenAPI docs |

---

## Architecture

Each feature is a module with the same layers: the **router** handles HTTP only, the **service** holds the business logic (reused by routes, workers, scripts and tests), and **models** define the database tables.

```
app/
  main.py          FastAPI app: error handlers, routers, startup (admin seed)
  config.py        Settings, all read from environment variables / .env
  errors.py        AppError, one consistent error format, error docs helper
  db.py            Postgres connection pool, per-request sessions (SessionDep)
  redis_client.py  Shared Redis client
  geo.py           Distance and random-point helpers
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
migrations/        Alembic database migrations
tests/             Unit and integration tests (cases listed in TEST_CASES.md)
```

### How authentication works
1. **Register/login**: the auth service hashes or checks the password (Argon2, run in a background thread so it doesn't block other requests). It then creates an access token (JWT with user id + role) and a refresh token (random string; only its SHA-256 hash is stored). A login with an unknown email still runs a full password check against a dummy hash, so response time doesn't reveal which emails have accounts.
2. **Every protected request**: `CurrentUser` reads the user id and role from the access token alone, with no database query, so auth stays fast under load. `require_roles(...)` then checks the role.
3. **Refresh**: one conditional `UPDATE ... WHERE not revoked AND not expired` marks the old refresh token used and returns its owner. If the same token is sent twice at the same moment, only one request wins.

### Data model
- `users`: every account (email unique and stored lowercase, Argon2 password hash, role, name, phone).
- `restaurants` / `riders`: extra details for those roles. They share the user's id, so a restaurant's id **is** its user id.
- `refresh_tokens`: hashed refresh tokens with expiry and revocation time.

---

## Testing

Test cases are documented in [`TEST_CASES.md`](TEST_CASES.md) with IDs (e.g. `U1.4` for unit, `I1.7` for integration). Each test in `tests/` references its ID. Integration tests use real Postgres and Redis from Docker Compose, because things like row locks can't be faked reliably. They run on separate test databases (see [Run the tests](#6-run-the-tests)).

---

## Limitations

Current known limitations (updated as modules are built):

**Not built yet**
- Orders, payments, rider locations, dispatch, tracking and AI support (see [Feature status](#feature-status)).
- **Deployment is not set up yet.** It will target Render; on the free tier there are no background workers and web services sleep after about 15 minutes idle (details in `PLAN.md`).

**Auth**
- **Password hashing uses a lot of memory.** Argon2 runs with its library defaults: 64 MB of RAM per hash, up to one per worker thread at once. A burst of simultaneous logins or registrations can use several hundred MB, which can crash a small (512 MB) server. Lowering the Argon2 settings (e.g. OWASP's 19 MB profile) and limiting concurrent hashes would fix this.
- **Access tokens can't be revoked early.** Logout revokes the refresh token, but the current access token keeps working until it expires (at most `JWT_ACCESS_MINUTES`). The same applies to a deleted account. This is the trade-off for checking tokens without a database query.
- **No refresh token reuse detection.** If a stolen refresh token is used, we don't revoke the rest of that user's tokens.
- **No email verification, password reset, profile update or account deletion** endpoints.
- **No rate limiting on login yet** (planned in the bonus phase), so password guessing isn't throttled.
- **Used and expired refresh tokens are never deleted**, so the `refresh_tokens` table keeps growing. A periodic cleanup job can be added with the queue.
- **One admin, from config.** Changing `ADMIN_PASSWORD` later does not update an existing admin account.

**Eval hook**
- Eval actors get a random password that is never shown, so they can't log in by password; they use the returned tokens (and refresh tokens).
- Eval riders don't have a location yet; rider locations come with the rider location module.
- At most `EVAL_MAX_ACTORS_PER_TYPE` actors of each type per request (200 by default).

**Local setup**
- **The test databases live on the same Docker Postgres and Redis servers** as the development ones. The data is fully separate (`tomato_test` database, Redis db `1`), but the servers are shared. Production (Render) uses its own servers, so it is never touched by tests.
- **Local Docker credentials are fixed** (`tomato`/`tomato`) in `docker-compose.yml`. They're for local development only and must match `DATABASE_URL`.
