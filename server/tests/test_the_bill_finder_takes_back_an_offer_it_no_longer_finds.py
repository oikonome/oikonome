"""A cadence or fee offer on the Bills page is one the finder finds today.

A complete detection pass withdraws each pending cadence offer, and each
offer to attach a fee, that it did not find again, and offers it again
the night it is found again. Those are the offers every pass judges from
the whole history under an id that never drifts. Nothing else is
withdrawn: not an offer to add a series or a new price (their ids carry a
rounded amount or a month, and a price is judged only near its due date),
not an offer a person already decided, not one another job filed, not
one about a paused bill, and nothing from a pass that skipped the search
or stopped partway. A person deciding an offer while the pass runs keeps
their decision."""

import datetime as dt
import os
import unittest
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import bills

from .util import TEST_DB, TODAY, add_bill, add_txn, make_db, write_config

DUES = "HARBOR LIGHTS CLUB DUES"


def _months_back(n: int, day: int) -> dt.date:
    y, m = TODAY.year, TODAY.month - n
    while m <= 0:
        y, m = y - 1, m + 12
    return dt.date(y, m, day)


class _Case(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _status(self, pid):
        row = self.conn.execute(
            "SELECT status FROM bill_proposals WHERE id=%s", (pid,)).fetchone()
        return row and row["status"]

    def _pending(self, kind, payee=None):
        return self.conn.execute(
            "SELECT * FROM bill_proposals WHERE kind=%s AND status='pending'"
            " AND (%s::text IS NULL OR payee=%s) ORDER BY id",
            (kind, payee, payee)).fetchall()

    def _plant(self, pid, kind, payee, status="pending", evidence="{}"):
        self.conn.execute(
            "INSERT INTO bill_proposals (id, kind, payee, amount, evidence,"
            " status, created_at) VALUES (%s,%s,%s,10,%s::jsonb,%s,now())",
            (pid, kind, payee, evidence, status))

    def _other_conn(self):
        tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        dsn = os.environ.get(
            "OIKONOME_TEST_DSN",
            f"postgresql://oikonome_app:apppass@127.0.0.1:5433/{TEST_DB}")
        return tenancy.tenant_connect(tid, dsn)


class AStoreWithTwoBills(_Case):
    """Two monthly plans at one store, one paid around the 5th and one
    around the 19th. Read together, their payments look like one bill paid
    every two weeks. A cadence offer made from that reading is withdrawn
    once the pass reads each bill's own payments."""

    def setUp(self):
        super().setUp()
        for n in (4, 3, 2, 1):
            add_txn(self.conn, _months_back(n, 5), 60.00, "LAKESIDE FIBER")
            add_txn(self.conn, _months_back(n, 19), 58.00, "LAKESIDE FIBER")
        add_txn(self.conn, _months_back(0, 5), 60.00, "LAKESIDE FIBER")
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        # alone at the store, the bill really is paid twice a month, and
        # the pass offers that cadence
        bills.run(self.conn, TODAY)
        [offer] = self._pending("frequency_change", "Lakeside Fiber")
        self.pid = offer["id"]

    def _add_sibling(self):
        add_bill(self.conn, "Lakeside Fiber Phone", 58.00,
                 next_due=_months_back(0, 19), merchant="Lakeside Fiber")

    def test_an_every_two_weeks_offer_the_finder_no_longer_makes_is_withdrawn(self):
        self._add_sibling()
        # an offer filed under the id a combined reading of both bills'
        # payments would give it
        old = bills._sig("freq", "lakeside", 14, 30)
        self.conn.execute(
            "INSERT INTO bill_proposals (id, kind, payee, amount, frequency,"
            " interval, evidence, status, created_at) VALUES (%s,"
            " 'frequency_change', 'Lakeside Fiber', 59, 'WEEKLY', 2,"
            " '{\"old_cycle_days\": 30}'::jsonb, 'pending', now())", (old,))
        bills.run(self.conn, TODAY)
        self.assertEqual(self._pending("frequency_change"), [])
        self.assertEqual(self._status(old), "superseded")
        self.assertEqual(self._status(self.pid), "superseded")

    def test_a_pass_that_stops_partway_withdraws_nothing(self):
        self._add_sibling()
        with mock.patch.object(bills, "_propose_income",
                               side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "pending")

    def test_a_withdrawn_cadence_offer_found_again_is_offered_again(self):
        self._add_sibling()
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "superseded")
        bills.delete_bill(self.conn, "Lakeside Fiber Phone")
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "pending")

    def test_an_offer_found_again_keeps_its_row(self):
        before = self.conn.execute(
            "SELECT created_at FROM bill_proposals WHERE id=%s",
            (self.pid,)).fetchone()["created_at"]
        bills.run(self.conn, TODAY)
        row = self.conn.execute(
            "SELECT status, created_at FROM bill_proposals WHERE id=%s",
            (self.pid,)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["created_at"], before)

    def test_a_paused_bills_offer_is_left_alone(self):
        # the pass does not watch a paused bill, so it has not judged the
        # offer about it again
        self._add_sibling()
        write_config(self.conn, disabled_bills=["Lakeside Fiber"])
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "pending")

    def test_a_decided_offer_is_never_withdrawn(self):
        self.conn.execute("UPDATE bill_proposals SET status='rejected' "
                          "WHERE id=%s", (self.pid,))
        self._plant("prop:old-approved", "remove", "Lakeside Fiber",
                    status="approved")
        self._add_sibling()
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "rejected")
        self.assertEqual(self._status("prop:old-approved"), "approved")

    def test_a_decision_made_while_the_pass_runs_stands(self):
        self._add_sibling()
        other = self._other_conn()
        real = bills._propose_income

        def decide_meanwhile(*a, **kw):
            other.execute("UPDATE bill_proposals SET status='rejected', "
                          "decided_at=now() WHERE id=%s", (self.pid,))
            return real(*a, **kw)
        try:
            with mock.patch.object(bills, "_propose_income",
                                   side_effect=decide_meanwhile):
                bills.run(self.conn, TODAY)
        finally:
            other.close()
        self.assertEqual(self._status(self.pid), "rejected")

    def test_an_offer_a_person_holds_is_skipped_not_waited_on(self):
        self._add_sibling()
        other = self._other_conn()
        try:
            with other.transaction():
                other.execute("SELECT 1 FROM bill_proposals WHERE id=%s "
                              "FOR UPDATE", (self.pid,))
                self.conn.execute("SET lock_timeout = '5s'")
                bills.run(self.conn, TODAY)
                other.execute("UPDATE bill_proposals SET status='rejected' "
                              "WHERE id=%s", (self.pid,))
        finally:
            self.conn.execute("RESET lock_timeout")
            other.close()
        self.assertEqual(self._status(self.pid), "rejected")


class AFeeBesideABill(_Case):
    """An offer to ride a small fee with the bill it is charged beside."""

    def setUp(self):
        super().setUp()
        for n in (5, 4, 3, 2, 1, 0):
            day = _months_back(n, 5)
            add_txn(self.conn, day, 60.00, "LAKESIDE FIBER")
            add_txn(self.conn, day, 2.95, "PAYSTREAM CONVENIENCE FEE",
                    txn_id=f"fee-{n}")
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        bills.run(self.conn, TODAY)
        [offer] = self._pending("attach")
        self.pid = offer["id"]

    def _turned_down_elsewhere(self):
        # the household said no to this fee riding with this bill, on a
        # row under another id (an earlier name of the bill, another copy)
        self._plant("prop:fee-said-no", "attach", "PAYSTREAM CONVENIENCE FEE",
                    status="rejected",
                    evidence='{"bill_payee": "Lakeside Fiber"}')

    def test_a_fee_offer_whose_rejection_now_matches_is_withdrawn(self):
        self._turned_down_elsewhere()
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "superseded")

    def test_a_pass_that_skips_the_search_withdraws_no_fee_offer(self):
        self._turned_down_elsewhere()
        bills.run(self.conn, TODAY, propose=False)
        self.assertEqual(self._status(self.pid), "pending")

    def test_a_withdrawn_fee_offer_found_again_is_offered_again(self):
        self.conn.execute("UPDATE transactions SET removed=1 "
                          "WHERE id LIKE 'fee-%%'")
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "superseded")
        self.conn.execute("UPDATE transactions SET removed=0 "
                          "WHERE id LIKE 'fee-%%'")
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "pending")
        ev = self.conn.execute("SELECT evidence FROM bill_proposals "
                               "WHERE id=%s", (self.pid,)).fetchone()
        self.assertNotIn(bills.UNFOUND_MARK, ev["evidence"])


class ANewSeries(_Case):
    """An offer to add a series names a rounded amount in its id, so a
    re-reading may file a twin; it is never swept."""

    def setUp(self):
        super().setUp()
        for i in range(6):
            add_txn(self.conn, _months_back(i + 1, 8), 42.0, DUES,
                    primary="GENERAL_SERVICES", account="chk",
                    txn_id=f"dues-{i}")
        bills.run(self.conn, TODAY)
        [offer] = self._pending("add", DUES)
        self.pid = offer["id"]

    def test_an_add_offer_is_never_withdrawn_by_the_sweep(self):
        self.conn.execute("UPDATE transactions SET removed=1 "
                          "WHERE id LIKE 'dues-%%'")
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status(self.pid), "pending")

    def test_offers_another_job_files_are_not_the_finders_to_withdraw(self):
        self._plant("prop:plaid:stream-1", "add", "Northwind Streaming",
                    evidence='{"source": "plaid_recurring"}')
        self._plant("prop:name-offer", "merchant", "Northwind Store",
                    evidence='{"bill_payee": "Northwind"}')
        bills.run(self.conn, TODAY)
        self.assertEqual(self._status("prop:plaid:stream-1"), "pending")
        self.assertEqual(self._status("prop:name-offer"), "pending")


class ANewPrice(_Case):
    """A price change is judged only around the due date nearest today, so
    it drops out of the pass's view later in the cycle while still true."""

    def test_a_price_offer_survives_a_pass_mid_cycle(self):
        for n in (4, 3, 2, 1):
            add_txn(self.conn, _months_back(n, 5), 60.00, "LAKESIDE FIBER")
        add_txn(self.conn, _months_back(0, 5), 95.00, "LAKESIDE FIBER")
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(0, 5), merchant="Lakeside Fiber")
        first = _months_back(0, 6)
        bills.run(self.conn, first)
        [offer] = self._pending("amount_change")
        for later in (first + dt.timedelta(days=d) for d in (9, 15, 22)):
            bills.run(self.conn, later)
            self.assertEqual(self._status(offer["id"]), "pending", later)


if __name__ == "__main__":
    unittest.main()
