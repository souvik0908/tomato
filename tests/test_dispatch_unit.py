"""Unit tests for dispatch settings and the worker schedule (TEST_CASES.md U5.1, U5.2)."""

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.worker import every


def test_retry_seconds_must_divide_a_minute():  # U5.1
    with pytest.raises(ValidationError) as error:
        Settings(dispatch_retry_seconds=7)
    assert [err["loc"][0] for err in error.value.errors()] == ["dispatch_retry_seconds"]
    assert Settings(dispatch_retry_seconds=10).dispatch_retry_seconds == 10


def test_every():  # U5.2
    assert every(10) == {0, 10, 20, 30, 40, 50}
    assert len(every(5)) == 12
