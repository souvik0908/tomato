"""
Money handling.

Amounts are Decimal in Python and NUMERIC(12, 2) in Postgres, so there are
no floating-point rounding errors (0.1 + 0.2 is exactly 0.3). In JSON they
are sent as plain numbers with 2 decimals (e.g. 450.5), which clients expect.
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated

from pydantic import Field, PlainSerializer

MONEY_PRECISION = 12  # total digits, e.g. up to 9,999,999,999.99
MONEY_SCALE = 2  # digits after the decimal point

# Use in response schemas: a Decimal that is written to JSON as a number.
Money = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]

# Use in request schemas for prices: positive, at most 2 decimals.
Price = Annotated[Decimal, Field(gt=0, le=100_000, decimal_places=2)]


def round_money(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
