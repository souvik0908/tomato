"""Unit tests for rate limiting rules (TEST_CASES.md U9.1 to U9.2)."""

import uuid

import pytest

from app.auth.security import create_access_token
from app.rate_limit import Rule, caller, rule_for


@pytest.mark.parametrize(
    ("method", "path", "group"),
    [
        ("POST", "/api/auth/login", "auth"),
        ("POST", "/api/auth/register", "auth"),
        ("POST", "/api/auth/refresh", "general"),
        ("POST", f"/api/riders/{uuid.uuid4()}/location", "pings"),
        ("GET", f"/api/riders/{uuid.uuid4()}/offers", "general"),
        ("POST", "/api/support/ask", "support"),
        ("GET", "/api/admin/delays", "general"),
        ("POST", "/api/orders", "general"),
        ("GET", f"/api/orders/{uuid.uuid4()}/track", "general"),
        ("POST", "/api/payments/webhook", None),
        ("POST", "/api/eval/actors", None),
        ("GET", "/health", None),
        ("GET", "/docs", None),
        ("GET", "/openapi.json", None),
    ],
)
def test_rule_for(method, path, group):  # U9.1
    rule = rule_for(method, path)
    assert (rule.group if rule else None) == group
    if group == "auth":
        assert rule.per_ip


def scope(headers=(), query=b"", ip="10.1.2.3") -> dict:
    return {
        "type": "http",
        # ASGI servers always send header names in lowercase.
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
        "query_string": query,
        "client": (ip, 5000),
    }


def test_caller():  # U9.2
    user_id = uuid.uuid4()
    token = create_access_token(user_id, "customer", 5)
    by_user = Rule("general", 10)
    by_ip = Rule("auth", 10, per_ip=True)

    assert caller(scope([("Authorization", f"Bearer {token}")]), by_user) == f"user:{user_id}"
    assert caller(scope(query=f"token={token}".encode()), by_user) == f"user:{user_id}"
    assert caller(scope(), by_user) == "ip:10.1.2.3"
    assert caller(scope([("Authorization", "Bearer nonsense")]), by_user) == "ip:10.1.2.3"
    expired = create_access_token(user_id, "customer", -1)
    assert caller(scope([("Authorization", f"Bearer {expired}")]), by_user) == "ip:10.1.2.3"
    # Login and register are counted per IP, even with a valid token.
    assert caller(scope([("Authorization", f"Bearer {token}")]), by_ip) == "ip:10.1.2.3"
    assert caller({"type": "http", "headers": []}, by_ip) == "ip:unknown"
