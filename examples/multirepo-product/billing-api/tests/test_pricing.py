from __future__ import annotations

import unittest

from api.pricing import quote_total


class BillingApiTest(unittest.TestCase):
    def test_quote_total_nominal(self) -> None:
        self.assertEqual(
            quote_total(100.0),
            {"amount_ht": 100.0, "vat_amount": 20.0, "amount_ttc": 120.0},
        )

    def test_quote_total_rejects_negative(self) -> None:
        with self.assertRaises(ValueError):
            quote_total(-1.0)


if __name__ == "__main__":
    unittest.main()
