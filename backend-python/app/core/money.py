from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

MONEY_QUANT = Decimal("0.01")
CENTS_FACTOR = Decimal("100")


def to_decimal(value: Decimal | int | str | float) -> Decimal:
    """Convert yuan numeric input to Decimal rounded to 2 decimal places (ROUND_HALF_UP)."""
    if isinstance(value, Decimal):
        return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if isinstance(value, float):
        return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(value).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def yuan_to_cents(value: Decimal | int | str | float) -> int:
    """Convert yuan amount to integer cents using Decimal ROUND_HALF_UP.

    Example: yuan_to_cents("19.995") -> 2000.
    """
    dec = to_decimal(value)
    return int((dec * CENTS_FACTOR).to_integral_exact(rounding=ROUND_HALF_UP))


def cents_to_yuan_decimal(cents: int) -> Decimal:
    """Convert integer cents stored in DB to exact 2-decimal yuan Decimal."""
    return (Decimal(int(cents)) / CENTS_FACTOR).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def cents_to_yuan_str(cents: int) -> str:
    """Format integer cents as exact 2-decimal yuan string (e.g. 2000 -> '20.00')."""
    return f"{cents_to_yuan_decimal(cents):.2f}"


def cents_to_yuan_float(cents: int) -> float:
    """Boundary-only conversion for legacy compat JSON numeric price field."""
    return float(cents_to_yuan_decimal(cents))


def format_money(value: Decimal | int | str | float) -> str:
    return f"{to_decimal(value):.2f}"


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()


def serialize_decimal_safe(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return format_money(obj)
    return obj
