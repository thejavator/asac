"""Billing API provider (Wave 1 — publishes openapi:billing-v2)."""

from __future__ import annotations


def quote_total(amount_ht: float, vat_rate: float = 0.20) -> dict[str, float]:
    """Return a JSON-serializable billing quote payload."""
    if amount_ht < 0 or vat_rate < 0:
        raise ValueError("negative values are not allowed")
    vat_amount = round(amount_ht * vat_rate, 2)
    return {
        "amount_ht": round(amount_ht, 2),
        "vat_amount": vat_amount,
        "amount_ttc": round(amount_ht + vat_amount, 2),
    }
