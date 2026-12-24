"""A bill due on the 29th, 30th or 31st keeps its day through a short month.

In a month without that day the bill's next due date is the month's last
day. The day itself is the rule (`recurrence.byMonthDay`), not that clamped
date: a save that sets no new date keeps the rule's day, and a form that
asks for a day of the month sends the day beside the date, so a bill typed
as due on the 31st in February is due on the 31st in March. Figures and
names are invented."""

import calendar
import datetime as dt
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills, budget
from oikonome.engine.compat import as_dict

from .util import _ensure_db, add_bill, make_db, seed_accounts, write_config

D = dt.date
NAME = "Northwind Rentals"


def _rule(row) -> dict:
    return as_dict(row["raw"])["recurrence"]


def _dates(row, months) -> list[dt.date]:
    b = {"recurrence": _rule(row), "anchor": row["due_on"]}
    return [d for y, m in months
            for d in budget._occurrences_in_month(b, y, m)]


class AnEditThatSetsNoDateKeepsTheDay(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def _bill(self, day, due, **kw):
        add_bill(self.conn, NAME, 1475.0, by_month_day=[day], next_due=due,
                 **kw)

    def _save(self, amount=1525.0, **kw):
        bills.save_bill(self.conn, **{**dict(
            payee=NAME, amount=amount, frequency="MONTHLY", interval=1), **kw})
        return bills.get_bill(self.conn, NAME)

    def test_an_amount_edit_in_a_short_month_keeps_the_day(self):
        for day, due in ((31, D(2026, 11, 30)), (31, D(2027, 2, 28)),
                         (30, D(2027, 2, 28)), (29, D(2027, 2, 28)),
                         (-1, D(2026, 11, 30))):
            with self.subTest(day=day, due=due):
                self._bill(day, due)
                row = self._save()
                self.assertEqual(_rule(row)["byMonthDay"], [day])
                self.assertEqual(row["due_on"], due)

    def test_the_months_after_fall_on_the_day_itself(self):
        self._bill(31, D(2026, 11, 30))
        row = self._save()
        self.assertEqual(
            _dates(row, [(2026, 12), (2027, 1), (2027, 2), (2027, 3)]),
            [D(2026, 12, 31), D(2027, 1, 31), D(2027, 2, 28),
             D(2027, 3, 31)])

    def test_the_stored_date_sent_back_is_no_move(self):
        self._bill(31, D(2026, 11, 30))
        row = self._save(next_due="2026-11-30")
        self.assertEqual(_rule(row)["byMonthDay"], [31])

    def test_a_new_date_is_the_new_day(self):
        self._bill(31, D(2026, 11, 30))
        row = self._save(next_due="2026-12-12")
        self.assertEqual(_rule(row)["byMonthDay"], [12])
        self.assertEqual(row["due_on"], D(2026, 12, 12))

    def test_a_quarterly_bill_keeps_its_day_too(self):
        self._bill(31, D(2026, 11, 30), interval=3)
        row = self._save(interval=3)
        self.assertEqual(_rule(row)["byMonthDay"], [31])

    def test_leaving_several_days_keeps_the_one_the_bill_is_due_on(self):
        for days, due, kept in (([1, 15], D(2027, 1, 15), 15),
                                ([1, 15], D(2027, 1, 1), 1),
                                ([15, 31], D(2027, 2, 28), 31),
                                ([15, -1], D(2027, 2, 28), -1)):
            for sent in ({}, {"next_due": due}):
                with self.subTest(days=days, due=due, sent=sent):
                    self.conn.execute("DELETE FROM bills")
                    add_bill(self.conn, NAME, 1475.0, by_month_day=days,
                             next_due=due)
                    row = self._save(interval=3, **sent)
                    self.assertEqual(_rule(row)["byMonthDay"], [kept])
                    self.assertEqual(row["due_on"], due)


class ALedgerFitCarriesTheDay(unittest.TestCase):
    """The fit behind "edit with these values" and "suggest from history":
    its next date is the day in that month, and the day travels with it."""

    @staticmethod
    def _events(day, months):
        return [{"date": D(y, m, min(day, calendar.monthrange(y, m)[1])),
                 "amount": 50.0, "txn_id": f"{y}-{m}"} for y, m in months]

    def test_the_fit_names_the_day_and_its_real_next_date(self):
        months = [(2026, m) for m in range(6, 12)]
        for day in (15, 28, 29, 30, 31):
            with self.subTest(day=day):
                fit = bills.ledger_fit(self._events(day, months),
                                       D(2026, 12, 2))
                self.assertEqual(fit["by_month_day"], [day])
                self.assertEqual(fit["next_due"], f"2026-12-{day}")
                self.assertEqual(fit["cadence"], "MONTHLY:1")

    def test_a_next_date_in_a_short_month_is_its_last_day(self):
        months = [(2026, 9), (2026, 10), (2026, 11), (2026, 12), (2027, 1)]
        fit = bills.ledger_fit(self._events(31, months), D(2027, 2, 2))
        self.assertEqual((fit["next_due"], fit["by_month_day"]),
                         ("2027-02-28", [31]))

    def test_a_dismissed_hint_is_not_raised_again_for_its_day(self):
        fit = bills.ledger_fit(
            self._events(30, [(2026, m) for m in range(6, 12)]),
            D(2026, 12, 2))
        kept = {"kind": "occurrence", "cadence": "MONTHLY:1", "amount": 50.0}
        for days in (None, [30], [29]):
            with self.subTest(days=days):
                self.assertTrue(bills.fit_matches_dismissal(
                    fit, {**kept, "by_month_day": days}))
        self.assertFalse(bills.fit_matches_dismissal(
            fit, {**kept, "by_month_day": [15, -1]}))


class ADayNamedBesideAClampedDateIsTheRule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from oikonome.web import security
        security._limiter._hits.clear()
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        r = cls.client.post("/api/signup", data={
            "email": f"shortmonth-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()

    def _save(self, payee, **kw):
        return self.client.post("/api/bills/save", json={
            "payee": payee, "amount": 640, "next_due": "2027-02-28", **kw})

    def _row(self, payee):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return bills.get_bill(conn, payee)
        finally:
            conn.close()

    def test_a_monthly_and_a_quarterly_bill_take_the_day(self):
        for cadence, payee in (("MONTHLY:1", "Fernhill Storage"),
                               ("MONTHLY:3", "Fernhill Water")):
            with self.subTest(cadence=cadence):
                r = self._save(payee, cadence=cadence, by_month_day=[31])
                self.assertEqual(r.status_code, 200, r.text)
                row = self._row(payee)
                self.assertEqual(_rule(row)["byMonthDay"], [31])
                self.assertEqual(row["due_on"], D(2027, 2, 28))
                self.assertEqual(_dates(row, [(2027, 5)]), [D(2027, 5, 31)])

    def test_days_on_a_rule_that_cannot_hold_them_are_refused(self):
        for cadence, days in (("MONTHLY:3", [15, -1]), ("WEEKLY:1", [31]),
                              ("YEARLY:1", [31])):
            with self.subTest(cadence=cadence, days=days):
                r = self._save("Fernhill Refused", cadence=cadence,
                               by_month_day=days)
                self.assertEqual(r.status_code, 400, r.text)
        self.assertIsNone(self._row("Fernhill Refused"))


if __name__ == "__main__":
    unittest.main()
