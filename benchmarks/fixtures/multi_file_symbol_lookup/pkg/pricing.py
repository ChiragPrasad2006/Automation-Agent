"""Pricing helpers for the demo cart."""

from __future__ import annotations

UNIT_PRICE = 19.99
BULK_DISCOUNT = 0.15


def unit_price(quantity: int) -> float:
    """The price of one unit before any discount."""
    return UNIT_PRICE * max(1, quantity)


def discounted_price(quantity: int) -> float:
    """The price of a bulk order after the bulk discount."""
    price = unit_price(quantity)
    if quantity >= 10:
        price -= price * BULK_DISCOUNT
    return round(price, 2)
