"""Checkout Web consumer (Wave 2 — consumes openapi:billing-v2)."""

from __future__ import annotations


def format_summary(quote: dict[str, float]) -> str:
    """Format a billing-api quote dictionary for the checkout summary banner."""
    return (
        f"HT {quote['amount_ht']:.2f} € · "
        f"TVA {quote['vat_amount']:.2f} € · "
        f"TTC {quote['amount_ttc']:.2f} €"
    )
