from __future__ import annotations

import unittest

from app.discounts import subtotal, total_with_vat, vat


class DiscountsBaselineTest(unittest.TestCase):
    def test_subtotal_rounds_to_cents(self) -> None:
        self.assertEqual(subtotal([10.0, 19.99]), 29.99)

    def test_vat_nominal(self) -> None:
        self.assertEqual(vat(100.0), 20.0)

    def test_total_with_vat(self) -> None:
        self.assertEqual(total_with_vat([50.0, 50.0]), 120.0)

    def test_negative_rejected(self) -> None:
        with self.assertRaises(ValueError):
            subtotal([-1.0])
        with self.assertRaises(ValueError):
            vat(-10.0)


if __name__ == "__main__":
    unittest.main()
