"""
Rate limiting (bonus): a per-minute request counter in Redis, per caller and
per group of endpoints.

Groups and their limits (per minute, set in .env):
    auth     POST /api/auth/login and /register   per IP     RATE_LIMIT_AUTH_PER_MINUTE (20)
    pings    POST /api/riders/{id}/location       per user   RATE_LIMIT_PINGS_PER_MINUTE (30)
    support  POST /api/support/ask                per user   RATE_LIMIT_SUPPORT_PER_MINUTE (10)
    general  every other /api/... request         per user   RATE_LIMIT_DEFAULT_PER_MINUTE (300)
"Per user" is the user in a valid access token (header, or ?token= for
tracking streams); without one, the caller's IP. Each request counts in one
group only, so a rider's pings never use up their general allowance.

Not limited: the payment webhook (the provider retries anyway), the eval test
hook (the graders' tests), and anything outside /api/ (/docs, /health).

How it works: each request increments the Redis key
rl:<group>:<caller>:<minute number>, which expires after a minute (fixed
windows: one round trip per request; the trade-off is that a caller can fit
up to twice the limit around a minute boundary). Over the limit, the answer is
429 RATE_LIMITED in the usual error format, with Retry-After (seconds until
the next minute). Every limited endpoint's response carries X-RateLimit-Limit
and X-RateLimit-Remaining.

If Redis can't be reached, requests are let through (and logged), so the API
stays up. Turn the whole thing off with RATE_LIMIT_ENABLED=false.

This is plain ASGI middleware rather than BaseHTTPMiddleware, so streaming
responses (live tracking) pass through untouched.
"""

import logging
import re
import time
from dataclasses import dataclass

from redis.exceptions import RedisError
from starlette.datastructures import Headers, QueryParams
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.security import decode_access_token
from app.config import settings
from app.errors import AppError, error_response
from app.redis_client import redis

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60
NOT_LIMITED = ("/api/payments/webhook", "/api/eval/")
AUTH_PATHS = ("/api/auth/login", "/api/auth/register")
PING_PATH = re.compile(r"^/api/riders/[^/]+/location$")


@dataclass(frozen=True)
class Rule:
    group: str
    limit: int  # requests per minute
    per_ip: bool = False  # count by IP even when a token is sent


def rule_for(method: str, path: str) -> Rule | None:
    """Which limit applies to this request, or None if it isn't limited."""
    if not path.startswith("/api/") or path.startswith(NOT_LIMITED):
        return None
    if method == "POST" and path in AUTH_PATHS:
        return Rule("auth", settings.rate_limit_auth_per_minute, per_ip=True)
    if method == "POST" and PING_PATH.match(path):
        return Rule("pings", settings.rate_limit_pings_per_minute)
    if method == "POST" and path == "/api/support/ask":
        return Rule("support", settings.rate_limit_support_per_minute)
    return Rule("general", settings.rate_limit_default_per_minute)


def caller(scope: Scope, rule: Rule) -> str:
    """Who is counted: "user:<id>" from a valid access token, else "ip:<address>"."""
    if not rule.per_ip:
        auth = Headers(scope=scope).get("authorization", "")
        token = auth[7:] if auth.lower().startswith("bearer ") else None
        token = token or QueryParams(scope.get("query_string", b"")).get("token")
        if token:
            try:
                return f"user:{decode_access_token(token).id}"
            except AppError:
                pass  # a bad token is counted by IP (the endpoint itself will reject it)
    client = scope.get("client")
    return f"ip:{client[0] if client else 'unknown'}"


async def count_request(rule: Rule, who: str) -> int | None:
    """Adds one request to this minute's counter. Returns the new count, or None
    if Redis is unreachable."""
    key = f"rl:{rule.group}:{who}:{int(time.time() // WINDOW_SECONDS)}"
    try:
        async with redis.pipeline(transaction=True) as pipe:
            count, _ = await pipe.incr(key).expire(key, WINDOW_SECONDS).execute()
        return count
    except RedisError:
        logger.warning("Rate limiting skipped: Redis is unreachable", exc_info=True)
        return None


def seconds_until_next_window() -> int:
    return WINDOW_SECONDS - int(time.time() % WINDOW_SECONDS)


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        rule = None
        if scope["type"] == "http" and settings.rate_limit_enabled:
            rule = rule_for(scope["method"], scope["path"])
        if rule is None:
            await self.app(scope, receive, send)
            return

        count = await count_request(rule, caller(scope, rule))
        if count is None:
            await self.app(scope, receive, send)
            return

        limit_headers = [
            (b"x-ratelimit-limit", str(rule.limit).encode()),
            (b"x-ratelimit-remaining", str(max(0, rule.limit - count)).encode()),
        ]

        if count > rule.limit:
            retry_after = seconds_until_next_window()
            response = error_response(
                429,
                "RATE_LIMITED",
                f"Too many requests. Try again in {retry_after} s.",
                {"group": rule.group, "limit_per_minute": rule.limit,
                 "retry_after_seconds": retry_after},
            )
            response.headers["Retry-After"] = str(retry_after)
            response.raw_headers.extend(limit_headers)
            await response(scope, receive, send)
            return

        async def send_with_limit_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *limit_headers]
            await send(message)

        await self.app(scope, receive, send_with_limit_headers)
