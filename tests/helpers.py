"""Small helpers shared by tests."""

import uuid


def unique_email(prefix: str = "user") -> str:
    """Tests share one database, so each test uses its own unique emails."""
    return f"{prefix}-{uuid.uuid4().hex[:10]}@tomato-test.com"


def auth(token: str) -> dict:
    """Authorization header for an access token."""
    return {"Authorization": f"Bearer {token}"}
