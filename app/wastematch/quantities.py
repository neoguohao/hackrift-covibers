"""Validation for weights shared by Snap and the simulation datasets."""

from decimal import Decimal, InvalidOperation
import math


def parse_kg(value: str | int | float) -> float:
    """Accept decimal values whose representation survives storage as a float."""
    if isinstance(value, bool):
        raise ValueError("Invalid waste quantity. Enter a finite number in kilograms.")
    try:
        original = Decimal(str(value))
        weight = float(value)
    except (TypeError, ValueError, OverflowError, InvalidOperation):
        raise ValueError("Invalid waste quantity. Enter a finite number in kilograms.") from None
    if not math.isfinite(weight):
        raise ValueError("Invalid waste quantity. Enter a finite number in kilograms.")
    if Decimal(str(weight)) != original:
        raise ValueError("Invalid waste quantity. This weight has more precision than can be stored.")
    return weight
