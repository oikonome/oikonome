"""One card linked through two connections keeps every row twice, once on
each account. The forecast's history reads take the serving account's rows
alone: a bill that card pays stays on the card, a seasonal bill still finds
one payment an occurrence, and one earlier purchase is not two
(specs/today-figures.md, "Card spending leaves checking when the household
pays the card"). Figures and names are invented."""

import datetime as dt
import unittest
import uuid

from oikonome.engine import budget, forecast

from .util import add_bill, add_txn, make_db, write_config

D = dt.date
NOW = D(2026, 11, 20)
# Jul 2025 .. Oct 2026
SEASON = [92, 90, 94, 101, 108, 114, 119, 121, 118, 110, 103, 97, 95, 93,
          96, 104]


class ACardLinkedTwice(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, food_monthly=600, other_monthly=600)
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, "
            "balance_current) VALUES ('copy', 'it1', 'Test Card (second)', "
            "'credit', 'credit card', 250)")
        group = str(uuid.uuid4())
        for rank, aid in enumerate(("card", "copy")):
            self.conn.execute(
                "INSERT INTO account_links (group_id, account_id, home_rank)"
                " VALUES (%s, %s, %s)", (group, aid, rank))
        forecast.forget_learned()

    def twice(self, on, amount, name, n):
        """The charge on the serving account and its copy, whose id sorts
        after it."""
        add_txn(self.conn, on, amount, name, txn_id=f"a-{n}")
        add_txn(self.conn, on, amount, name, account="copy",
                txn_id=f"z-{n}")

    def test_the_bill_stays_on_the_card(self):
        for m in (8, 9, 10):
            self.twice(D(2026, m, 25), 71.0, "NORTHWIND FIBER", m)
        add_bill(self.conn, "NORTHWIND FIBER", 71.0,
                 next_due=D(2026, 11, 25), last_seen=D(2026, 10, 25))
        cfg = budget.load_config(self.conn)
        occ = budget.upcoming_bill_occurrences(
            self.conn, cfg, NOW, D(2026, 11, 30))
        bills_ = [o["occ"]["bill"] for o in occ]
        self.assertEqual(
            forecast.bill_paying_accounts(self.conn, cfg, NOW, bills_),
            {"NORTHWIND FIBER": "card"})
        paid = forecast.bill_payments(self.conn, NOW, bills_, 400)
        self.assertEqual([a for _d, _x, a in paid["NORTHWIND FIBER"]],
                         ["card"] * 3)
        walk = forecast.build(self.conn, today=NOW)["pace_usual"]
        self.assertIn(("2026-11-25", -71.0, "NORTHWIND FIBER", "Test Card"),
                      walk["charged_bills"])
        self.assertNotIn("NORTHWIND FIBER",
                         [p for _d, _a, p in walk["checking_events"]])

    def test_a_seasonal_bill_keeps_its_estimate(self):
        for k, v in enumerate(SEASON):
            y, m = 2025 + (6 + k) // 12, (6 + k) % 12 + 1
            self.twice(D(y, m, 12), float(v), "NORTHWIND GAS", k)
        add_bill(self.conn, "NORTHWIND GAS", 104.0, next_due=D(2026, 12, 12),
                 last_seen=D(2026, 10, 12))
        f = forecast.build(self.conn, today=NOW)
        # 114 x (93 + 96 + 104) / (90 + 94 + 101)
        self.assertIn(("2026-12-12", -117.2, "NORTHWIND GAS (estimate)"),
                      [e[:3] for e in f["pace_usual"]["charged_bills"]])

    def test_one_earlier_purchase_is_not_a_habit(self):
        since = D(2026, 9, 21)
        self.twice(D(2026, 1, 15), 1500.0, "PINEHURST FURNITURE", "old")
        for k in range(60):
            add_txn(self.conn, since + dt.timedelta(days=k), 30.0,
                    f"MARKET {k % 7}")
        self.twice(D(2026, 10, 5), 1600.0, "PINEHURST FURNITURE", "new")
        rows, _start, _days = forecast.variable_rows_since(
            self.conn, NOW, since)
        for habit_of in (None, forecast.habit_lookup(
                self.conn, since - dt.timedelta(days=400), NOW)):
            with self.subTest(one_read=habit_of is not None):
                out = forecast.window_one_offs(self.conn, rows, since, 60,
                                               habit_of=habit_of)
                self.assertEqual([o["payee"] for o in out],
                                 ["PINEHURST FURNITURE"])


if __name__ == "__main__":
    unittest.main()
