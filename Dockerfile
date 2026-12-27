# Tomato API image (used by Render, and runnable locally).
#
# On start it applies database migrations, then serves the API with uvicorn.
# With RUN_WORKER_IN_API=true the queue worker runs inside the same process.
# All settings come from environment variables (see .env.example).

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
ENV PATH="/app/.venv/bin:$PATH"

# Render sets PORT. --proxy-headers makes the client IP (used by rate limiting)
# come from Render's X-Forwarded-For instead of the proxy's address.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips '*'"]
