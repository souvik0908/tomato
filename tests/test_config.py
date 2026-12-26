"""Unit tests for app.config (TEST_CASES.md U0.1 to U0.3, U0.9)."""

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_missing_settings_are_reported_by_name(monkeypatch):  # U0.9
    # Clear real environment variables and skip .env, so nothing is configured.
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    missing = {err["loc"][0] for err in error.value.errors()}
    assert missing == set(Settings.model_fields)


def test_short_jwt_secret_is_rejected(monkeypatch):  # U0.10
    monkeypatch.setenv("JWT_SECRET", "change-me")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert [err["loc"][0] for err in error.value.errors()] == ["jwt_secret"]


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgres://u:p@h:5432/db", "postgresql+asyncpg://u:p@h:5432/db"),  # U0.1
        ("postgresql://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),  # U0.2
        ("postgresql+asyncpg://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),  # U0.3
    ],
)
def test_database_url_uses_asyncpg_driver(monkeypatch, given, expected):
    monkeypatch.setenv("DATABASE_URL", given)
    assert Settings().database_url == expected
