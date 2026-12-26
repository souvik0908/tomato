# Tomato — Food Delivery Backend

Backend for a food delivery service handling about 50,000 orders a day in one city. When food is ready, the nearest free rider is offered the order. One order never goes to two riders, a rider never carries more than their capacity, and customers watch the rider move live with an ETA.

The full brief is in [`REQUIREMENTS.md`](REQUIREMENTS.md), and the build plan and checklist are in [`PLAN.md`](PLAN.md).

> **Status:** Phase 0 (project setup) is done. The features below are added module by module; see [Feature status](#feature-status).

---

## Feature status

| Area | Requirement | Status |
|---|---|---|
| Project setup, error format, `/docs`, health check | — | Done |
| Auth and roles (JWT), validation | M1 | Not started |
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
- **PostgreSQL** via SQLAlchemy (async) and **Alembic** migrations: orders, offers, payments
- **Redis**: rider locations, presence, and realtime messages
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
| `JWT_SECRET` | Secret used to sign login tokens. Use a long random string. | generate with `python -c "import secrets; print(secrets.token_hex(32))"` |
| `WEBHOOK_SECRET` | Secret for verifying payment webhook signatures | `whsec_aiopen_r2_test` (required value for the graders' tests) |
| `EVAL_ENABLED` | Turns on the `POST /api/eval/actors` test hook | `true` for local testing, `false` in real production |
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

Any free port works; 8010 is just an example.

### 6. Run the tests
Postgres and Redis must be running (step 3).
```bash
uv run pytest
```
Tests never touch the main databases. At the start of each run, the test setup:
- switches the app to `TEST_DATABASE_URL` and `TEST_REDIS_URL`
- refuses to run if either one is the same as the main setting
- creates the test Postgres database if it doesn't exist and migrates it to the latest schema
- empties the test Redis database
Lint:
```bash
uv run ruff check .
```

---

## Usage

### API documentation
Interactive OpenAPI docs are at **`/docs`**, and the raw spec is at `/openapi.json`. Each endpoint lists who may call it, its request and response bodies, required headers and possible errors.

### Error format
Every error, from any endpoint, has the same shape:
```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request is invalid",
    "details": { "errors": [{ "field": "body.quantity", "message": "Input should be a valid integer" }] }
  }
}
```

| Status | Code | When |
|---|---|---|
| 404 | `NOT_FOUND` | Unknown route |
| 405 | `METHOD_NOT_ALLOWED` | Wrong HTTP method for a route |
| 422 | `VALIDATION_ERROR` | Request body, query or path is invalid (`details.errors` lists each field) |
| 500 | `INTERNAL_ERROR` | Unexpected server error (internal details are never exposed) |
| 503 | `SERVICE_UNAVAILABLE` | Health check: Postgres or Redis unreachable |

Module-specific error codes (e.g. `ORDER_NOT_FOUND`) are documented per endpoint in `/docs`.

### Endpoints available now
| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/health` | Public | Checks Postgres and Redis |
| GET | `/docs` | Public | OpenAPI docs |

---

## Architecture

```
app/
  main.py          FastAPI app: registers error handlers and routers
  config.py        Settings, all read from environment variables / .env
  errors.py        AppError + handlers giving one consistent error format
  db.py            Postgres connection pool and per-request sessions
  redis_client.py  Shared Redis client
migrations/        Alembic database migrations
tests/             Unit and integration tests (cases listed in TEST_CASES.md)
```

Database tables are added together with the module that uses them.

---

## Testing

Test cases are documented in [`TEST_CASES.md`](TEST_CASES.md) with IDs (e.g. `U0.4` for unit, `I0.1` for integration). Each test in `tests/` references its ID. Integration tests use real Postgres and Redis from Docker Compose, because things like row locks can't be faked reliably. They run on separate test databases (see [Run the tests](#6-run-the-tests)).

---

## Limitations

Current known limitations (updated as modules are built):

- **Only the foundation exists so far.** None of the order, rider, dispatch, tracking, payment or support endpoints are built yet.
- **Locally, the test databases live on the same Docker Postgres and Redis servers** as the development ones. The data is fully separate (`tomato_test` database, Redis db `1`), but the servers are shared. Production (Render) uses its own servers, so it is never touched by tests.
- **Local Docker credentials are fixed** (`tomato`/`tomato`) in `docker-compose.yml`. They're for local development only and must match `DATABASE_URL`.
- **Deployment is not set up yet.** It will target Render; on the free tier there are no background workers and web services sleep after about 15 minutes idle (details in `PLAN.md`).
