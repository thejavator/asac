import unittest

from app.billing import subtotal


class BillingTest(unittest.TestCase):
    def test_subtotal_sums_items(self) -> None:
        self.assertEqual(subtotal([10.0, 2.5]), 12.5)

    def test_subtotal_rejects_negative(self) -> None:
        with self.assertRaises(ValueError):
            subtotal([-1.0])
