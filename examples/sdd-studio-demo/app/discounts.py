"""Pricing and discount helpers (baseline for SDD Studio & live grill-me demos)."""

from __future__ import annotations


def subtotal(prices: list[float]) -> float:
    """Return the cent-rounded pre-tax subtotal of *prices*."""
    if any(p < 0 for p in prices):
        raise ValueError("prices cannot be negative")
    return round(sum(prices), 2)


def vat(amount_ht: float, rate: float = 0.20) -> float:
    """Return the cent-rounded VAT for *amount_ht* at *rate*."""
    if amount_ht < 0 or rate < 0:
        raise ValueError("amount_ht and rate cannot be negative")
    return round(amount_ht * rate, 2)


def total_with_vat(prices: list[float], rate: float = 0.20) -> float:
    """Compute TTC by applying VAT once on the rounded subtotal."""
    ht = subtotal(prices)
    return round(ht + vat(ht, rate), 2)
