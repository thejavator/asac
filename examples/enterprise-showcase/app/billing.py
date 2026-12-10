"""Minimal billing module used to test the ticket-to-PR lifecycle."""

from __future__ import annotations


def subtotal(prices: list[float]) -> float:
    """Return the sum of positive line-item amounts, rounded to cents."""
    if any(p < 0 for p in prices):
        raise ValueError("line-item price cannot be negative")
    return round(sum(prices), 2)
