"""A merchant's monthly totals agree with its lifetime total.

The monthly table counts charges, not days with a charge, and leaves out
the same rows the lifetime figure does: the household's own transfers and
card payments. For a merchant whose whole history sits inside the table's
thirteen months, the months add up to the lifetime figure.
"""
import datetime as dt
import unittest

from oikonome.engine import bills

from .util import add_txn, make_db, write_config

TODAY = dt.date(2026, 7, 15)


class MonthsAddUpToLifetime(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def _history(self, name):
        h = bills.merchant_history(self.conn, name, today=TODAY)
        months = {m["month"]: (m["total"], m["count"]) for m in h["monthly"]}
        self.assertEqual(sum(t for t, _ in months.values()),
                         h["lifetime"]["total"])
        self.assertEqual(sum(c for _, c in months.values()),
                         h["lifetime"]["count"])
        return months, h

    def _add(self, day, amount, name, **kw):
        return add_txn(self.conn, day, amount, name.upper(), merchant=name,
                       **kw)

    def test_two_charges_on_one_day_are_two_charges(self):
        for amount in (21.0, 32.0, 53.0):
            self._add(dt.date(2026, 6, 5), amount, "Lantern Goods",
                      primary="GENERAL_MERCHANDISE")
        self._add(dt.date(2026, 6, 9), 11.0, "Lantern Goods",
                  primary="GENERAL_MERCHANDISE")
        months, _ = self._history("Lantern Goods")
        self.assertEqual(months, {"2026-06": (117.0, 4)})

    def test_two_deposits_on_one_day_are_two_deposits(self):
        for amount in (-410.0, -90.0):
            self._add(dt.date(2026, 6, 5), amount, "Harbor Tutoring",
                      primary="INCOME")
        months, h = self._history("Harbor Tutoring")
        self.assertTrue(h["inflow"])
        self.assertEqual(months, {"2026-06": (500.0, 2)})

    def test_a_transfer_is_in_neither_figure(self):
        for day in (3, 17):
            self._add(dt.date(2026, 6, day), 610.0, "Robin Sample",
                      primary="RENT_AND_UTILITIES")
        self._add(dt.date(2026, 6, 20), 730.0, "Robin Sample",
                  primary="TRANSFER_OUT")
        months, h = self._history("Robin Sample")
        self.assertEqual(months, {"2026-06": (1220.0, 2)})
        # the list still shows every matching row
        self.assertEqual(len(h["txns"]), 3)

    def test_a_card_payment_is_in_neither_figure(self):
        tid = self._add(dt.date(2026, 6, 10), 3900.0, "Northwind Card",
                        primary="LOAN_PAYMENTS")
        self.conn.execute(
            "UPDATE transactions SET category_detailed ="
            " 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT' WHERE id = %s", (tid,))
        months, _ = self._history("Northwind Card")
        self.assertEqual(months, {})


if __name__ == "__main__":
    unittest.main()
