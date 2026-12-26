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
| U0.9 | `Settings()` | no environment variables and no `.env` file | fails to start with a validation error naming all 5 missing settings | Config |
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
| I0.4 | Tests use the test Redis DB | test run started via pytest | read the app Redis client's db number | equals the db in `TEST_REDIS_URL` (e.g. `1`) | Test isolation |
| I0.2 | OpenAPI docs served | app running | `GET /docs`, `GET /openapi.json` | both `200`; openapi title is "Tomato API" | Contract (`/docs`) |
