"""Cart totals for the demo shop."""

from __future__ import annotations

from pkg.pricing import discounted_price

TAX_RATE = 0.08


def calculate_total(items: list[tuple[int, float]]) -> float:
    """The total of a cart: line prices plus tax."""
    subtotal = 0.0
    for quantity, price in items:
        subtotal += discounted_price(quantity) * price
    return round(subtotal + subtotal * TAX_RATE, 2)
