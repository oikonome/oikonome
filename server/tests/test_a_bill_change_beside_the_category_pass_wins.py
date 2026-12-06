"""A bill archived or recategorized while the category pass runs keeps its
new state.

The pass reads the bills, scans the ledger and only then writes its marks.
A bill archived (or given another transaction category) in between has its
own marks taken back by its save's pass right away; the running pass must
not then stamp the bill's old category back onto its rows from the read it
took before, nor take back the new mark the save's pass wrote. Every write
of the pass is a compare-and-write on what it read, and it locks no bill:
the bill writers (the detection run among them) take the bills in their
own order, and a pass holding bill locks deadlocked against them.
"""

import datetime as dt
import threading
import unittest
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import bills, budget

from .util import add_bill, add_txn, make_db, write_config

DAY = dt.date.today().replace(day=10)


class _Case(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        write_config(self.conn)
        self.row = add_txn(self.conn, DAY, 80.00, "LUMEN POWER CO",
                           account="chk", merchant="Lumen Power",
                           primary="GENERAL_SERVICES")
        add_bill(self.conn, "Lumen Power", 80.00, merchant="Lumen Power",
                 next_due=DAY + dt.timedelta(days=30),
                 txn_category="RENT_AND_UTILITIES")
        # nothing stamped yet: the pass under test is the first to reach
        # the row
        self.conn.execute("DELETE FROM manual_categories")
        self.conn.execute("UPDATE transactions SET category_override=NULL, "
                          "override_source=NULL")
        self.bill = bills._slug("Lumen Power")

    def other(self):
        c = tenancy.tenant_connect(
            self.tid,
            f"{self.conn.info.dsn} password={self.conn.info.password}")
        self.addCleanup(c.close)
        return c

    def pass_with(self, meanwhile):
        """Run the whole pass; `meanwhile` commits on a second connection
        after the pass read the bills and before it writes."""
        real = budget.bill_merchant_ids

        fired = []

        def between(conn, rows):
            if not fired:              # once: the save's own pass reads too
                fired.append(1)
                meanwhile(self.other())
            return real(conn, rows)
        with mock.patch.object(budget, "bill_merchant_ids", between):
            bills.apply_txn_categories(self.conn)

    def mark(self):
        return self.conn.execute(
            "SELECT t.category_override AS o, m.bill_id, m.category "
            "FROM transactions t LEFT JOIN manual_categories m "
            "ON m.transaction_id = t.id WHERE t.id = %s",
            (self.row,)).fetchone()


    def recat(self, c, stored="TRANSPORTATION"):
        """The bill's category changes and its save's own pass runs."""
        c.execute("UPDATE bills SET raw = jsonb_set(raw, '{txn_category}', "
                  "to_jsonb(%s::text)) WHERE id=%s", (stored, self.bill))
        bills.apply_txn_categories(c, bill_id=self.bill)

class CategoryPassRaceTests(_Case):

    def test_the_pass_stamps_when_nothing_changed(self):
        self.pass_with(lambda c: None)
        m = self.mark()
        self.assertEqual((m["o"], m["bill_id"]),
                         ("RENT_AND_UTILITIES", self.bill))

    def test_a_bill_archived_mid_pass_is_not_stamped(self):
        self.pass_with(lambda c: c.execute(
            "UPDATE bills SET active=0 WHERE id=%s", (self.bill,)))
        m = self.mark()
        self.assertIsNone(m["o"])
        self.assertIsNone(m["bill_id"])

    def test_a_bill_recategorized_mid_pass_keeps_its_new_category(self):
        self.pass_with(self.recat)
        m = self.mark()
        self.assertNotEqual(m["o"], "RENT_AND_UTILITIES")
        self.assertNotEqual(m["category"], "RENT_AND_UTILITIES")

    def test_the_new_mark_of_a_bill_recategorized_mid_pass_survives(self):
        # the row already carries the bill's old mark when the pass reads
        bills.apply_txn_categories(self.conn, bill_id=self.bill)
        self.assertEqual(self.mark()["category"], "RENT_AND_UTILITIES")
        self.pass_with(self.recat)
        m = self.mark()
        self.assertEqual((m["o"], m["bill_id"], m["category"]),
                         ("TRANSPORTATION", self.bill, "TRANSPORTATION"))


    def test_a_recategorization_landing_before_the_marks_scan_survives(self):
        self.recat_before_the_marks_scan("TRANSPORTATION")

    def test_a_stored_category_with_trailing_whitespace_keeps_its_mark(self):
        # the stamp trims tabs and newlines too; the revert's check of
        # the bill must read the stored category the same way
        self.recat_before_the_marks_scan("TRANSPORTATION\t")

    def recat_before_the_marks_scan(self, stored):
        # the save commits after the pass read the bills but before it
        # scans the marks: the scan sees the save's new mark while the
        # pass still holds the bill's old category
        bills.apply_txn_categories(self.conn, bill_id=self.bill)
        real = bills._kept_categories
        fired = []

        def after_bills_read(rows):
            kept = real(rows)
            if not fired:              # once: the save's own pass reads too
                fired.append(1)
                self.recat(self.other(), stored)
            return kept
        with mock.patch.object(bills, "_kept_categories", after_bills_read):
            bills.apply_txn_categories(self.conn)
        m = self.mark()
        self.assertEqual((m["o"], m["bill_id"], m["category"]),
                         ("TRANSPORTATION", self.bill, "TRANSPORTATION"))


class CategoryPassBesideDetectionTests(_Case):
    """The pass and the detection run (`bills.run`, one transaction that
    updates bills in its own order) never deadlock, whichever is part-way
    through when the other starts. A statement timeout turns a wait that
    would never end into a failure instead of a hang."""

    def setUp(self):
        super().setUp()
        add_bill(self.conn, "Aster Water", 40.00, merchant="Aster Water",
                 next_due=DAY + dt.timedelta(days=30),
                 txn_category="RENT_AND_UTILITIES")
        add_txn(self.conn, DAY, 40.00, "ASTER WATER", account="chk",
                merchant="Aster Water", primary="GENERAL_SERVICES")
        self.cap(self.conn)

    def cap(self, c):
        """A session-level cap on a POOLED connection outlives the test:
        the pool resets only the tenant scope on return, so the next
        checkout (another test's request) would inherit the 4 s cap and
        be cancelled by it. Take it back before the connection goes home
        (cleanups run last-in first-out, so this runs before its close)."""
        c.execute("SET statement_timeout = '4s'")
        self.addCleanup(c.execute, "RESET statement_timeout")

    def timed(self):
        c = self.other()
        self.cap(c)
        return c

    @staticmethod
    def hold_every_bill(conn):
        """What the run's maintenance does inside its transaction: update
        the bills, in its order (not id order)."""
        conn.execute("UPDATE bills SET synced_at = now() WHERE id IN "
                     "(SELECT id FROM bills ORDER BY payee DESC)")

    def in_thread(self, fn):
        out = {}

        def go():
            try:
                fn()
            except Exception as e:             # noqa: BLE001
                out["error"] = e
        t = threading.Thread(target=go)
        t.start()
        t.join(20)
        self.assertFalse(t.is_alive(), "the two never finished")
        return out.get("error")

    def test_the_pass_runs_while_detection_holds_the_bills(self):
        run_conn = self.timed()
        errors = []

        def maintain(conn, *a, **kw):
            self.hold_every_bill(conn)
            errors.append(self.in_thread(
                lambda: bills.apply_txn_categories(self.conn)))
        with mock.patch.object(bills, "_offer_income_cadence", maintain):
            bills.run(run_conn, propose=False)
        self.assertEqual(errors, [None])
        self.assertEqual(self.mark()["o"], "RENT_AND_UTILITIES")

    def test_detection_runs_while_the_pass_holds_its_rows(self):
        run_conn = self.timed()
        real = bills._revert_marks
        errors = []

        def detect():
            with mock.patch.object(bills, "_offer_income_cadence",
                                   lambda conn, *a, **kw:
                                   self.hold_every_bill(conn)), \
                 mock.patch.object(bills, "apply_txn_categories",
                                   lambda conn, **kw: {"applied": 0,
                                                       "reverted": 0}):
                bills.run(run_conn, propose=False)

        def between(conn, reverts, stats):
            errors.append(self.in_thread(detect))
            return real(conn, reverts, stats)
        with mock.patch.object(bills, "_revert_marks", between):
            bills.apply_txn_categories(self.conn)
        self.assertEqual(errors, [None])
        self.assertEqual(self.mark()["o"], "RENT_AND_UTILITIES")


if __name__ == "__main__":
    unittest.main()
