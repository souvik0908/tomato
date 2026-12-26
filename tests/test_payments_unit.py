"""Unit tests for webhook signatures (TEST_CASES.md U3.1 to U3.5)."""

import hashlib
import hmac

import pytest

from app.errors import AppError
from app.payments.signature import sign, signature_header, verify_signature

SECRET = "whsec_unit_test"
BODY = b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"x","amount":250}}'
NOW = 1_800_000_000
TOLERANCE = 300


def check(header, body=BODY, now=NOW):
    verify_signature(header, body, SECRET, TOLERANCE, now=now)


def assert_rejected(header, body=BODY, now=NOW):
    with pytest.raises(AppError) as error:
        check(header, body, now)
    assert (error.value.status_code, error.value.code) == (401, "INVALID_SIGNATURE")


def test_sign_matches_the_brief():  # U3.1
    expected = hmac.new(SECRET.encode(), f"{NOW}.".encode() + BODY, hashlib.sha256).hexdigest()
    assert sign(SECRET, NOW, BODY) == expected


def test_valid_signatures_pass():  # U3.2
    good = sign(SECRET, NOW, BODY)
    check(signature_header(SECRET, BODY, NOW))
    check(f"t={NOW}, v1={good}")
    check(f"t={NOW},v1={'0' * 64},v1={good}")


@pytest.mark.parametrize(
    "header",
    [None, "", "abc", f"t=abc,v1={'0' * 64}", f"t={NOW}", f"v1={'0' * 64}"],
    ids=["none", "empty", "garbage", "bad-t", "only-t", "only-v1"],
)
def test_malformed_headers_are_rejected(header):  # U3.3
    assert_rejected(header)


def test_tampering_is_rejected():  # U3.4
    assert_rejected(signature_header("another-secret", BODY, NOW))
    assert_rejected(signature_header(SECRET, BODY, NOW), body=BODY.replace(b"250", b"251"))
    # A valid signature moved onto a new timestamp no longer matches.
    assert_rejected(f"t={NOW - 1},v1={sign(SECRET, NOW, BODY)}", now=NOW - 1)


def test_timestamp_window():  # U3.5
    check(signature_header(SECRET, BODY, NOW - TOLERANCE))
    assert_rejected(signature_header(SECRET, BODY, NOW - TOLERANCE - 1))
    assert_rejected(signature_header(SECRET, BODY, NOW + TOLERANCE + 1))
