from __future__ import annotations

import unittest

from web.checkout import format_summary


class CheckoutConsumerTest(unittest.TestCase):
    def test_format_summary(self) -> None:
        quote = {"amount_ht": 100.0, "vat_amount": 20.0, "amount_ttc": 120.0}
        self.assertEqual(format_summary(quote), "HT 100.00 € · TVA 20.00 € · TTC 120.00 €")


if __name__ == "__main__":
    unittest.main()
