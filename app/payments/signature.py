"""
Webhook signatures.

The payment provider signs each webhook with a shared secret:

    X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>

Signing the timestamp together with the exact raw bytes of the body means
nobody without the secret can forge an event, change its body, or re-send an
old one with a new timestamp. The timestamp check then stops an old, captured
request from being replayed later.
"""

import hashlib
import hmac
import time

from app.errors import AppError


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """The hex HMAC-SHA256 the provider puts in `v1`."""
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signature_header(secret: str, body: bytes, timestamp: int | None = None) -> str:
    """Builds an X-Signature value. Used by tests and the simulator to act as the provider."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    return f"t={timestamp},v1={sign(secret, timestamp, body)}"


def _invalid(message: str) -> AppError:
    return AppError(401, "INVALID_SIGNATURE", message)


def _parse(header: str) -> tuple[int, list[str]]:
    """Splits "t=...,v1=..." into the timestamp and the v1 signatures (there may be several)."""
    timestamp, signatures = None, []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t" and value.isdigit():
            timestamp = int(value)
        elif key == "v1" and value:
            signatures.append(value.lower())
    if timestamp is None or not signatures:
        raise _invalid("X-Signature must look like t=<unix seconds>,v1=<hex signature>")
    return timestamp, signatures


def verify_signature(
    header: str | None, body: bytes, secret: str, tolerance_seconds: int, now: float | None = None
) -> None:
    """Raises 401 INVALID_SIGNATURE unless the header is a valid, recent signature of body."""
    if not header:
        raise _invalid("The X-Signature header is missing")
    timestamp, signatures = _parse(header)

    now = time.time() if now is None else now
    if abs(now - timestamp) > tolerance_seconds:
        raise _invalid("The signature timestamp is too old or too far in the future")

    expected = sign(secret, timestamp, body)
    # compare_digest takes the same time whether the first or last character
    # differs, so response timing can't be used to guess the signature.
    if not any(hmac.compare_digest(expected, given) for given in signatures):
        raise _invalid("The signature doesn't match")
