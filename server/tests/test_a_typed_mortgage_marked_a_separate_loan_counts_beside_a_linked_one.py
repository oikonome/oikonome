"""A linked mortgage takes the place of every typed-in mortgage the
household has not marked a separate loan — and never of one it has.

What breaks if these fail: a household with two mortgages, one linked
through a feed and one typed in by hand, has no way to keep the typed
one counted, so net worth reads too high by it and it leaves the debt
plan and the trend; or a guess from balances flips a whole loan in or
out on an ordinary payment (specs/counted-figures.md, "A typed-in
mortgage the household marks a separate loan counts beside a linked
one"). A household that marks nothing reads exactly what it reads
without the mark."""

import datetime as dt
import json
import pathlib
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.engine import debt, reporting
from oikonome.sync import restore

from .util import TODAY, _ensure_db, add_txn, make_db, write_config

HOME = {"name": "Home", "kind": "property", "value": 300000.0,
        "as_of": "2025-09-02", "acquired_on": "2025-09-02"}
SECOND = {"name": "Second Property", "kind": "property", "value": 100000.0,
          "as_of": "2025-09-02", "acquired_on": "2025-09-02"}
SECOND_LOAN = {"name": "Second Loan", "kind": "mortgage", "value": -50000.0,
               "as_of": "2026-05-04", "acquired_on": "2026-01-06"}
SEPARATE = dict(SECOND_LOAN, separate_loan=True)
HOME_TYPED = {"name": "Home Loan Typed", "kind": "mortgage",
              "value": -190000.0, "as_of": "2026-01-06",
              "acquired_on": "2025-09-02"}
MONTHS = ["2025-08", "2025-09", "2025-12", "2026-01", "2026-04",
          TODAY.isoformat()[:7]]
REPLACED = ("{} is not counted because a linked mortgage takes its place. "
            "If it is a different loan, mark it 'a separate loan' under "
            "Edit assets.")
COUNTED = "{} is counted: it is marked a separate loan from the linked mortgage."


def _linked(conn, aid, name, bal, first=TODAY - dt.timedelta(days=40)):
    conn.execute("INSERT INTO accounts (id,item_id,name,type,subtype,"
                 "balance_current) VALUES (%s,'it1',%s,'loan','mortgage',%s)",
                 (aid, name, bal))
    add_txn(conn, first, -1400.0, "LOAN PAYMENT", primary="LOAN_PAYMENTS",
            account=aid)


class SeparateLoanTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        # the seeded card is a debt of its own; the plan here is the loans
        self.conn.execute("UPDATE accounts SET balance_current = 0"
                          " WHERE id = 'card'")

    def tearDown(self):
        self.conn.close()

    def _nw(self):
        with mock.patch.object(reporting, "_reconstruct_trend",
                               return_value=[[m, 5000.0] for m in MONTHS]):
            return reporting.compute_networth(self.conn, today=TODAY)

    def _plan_ids(self):
        return sorted(d["id"] for d in debt.build(self.conn, TODAY)["debts"])

    def _snapshot_property(self):
        reporting.snapshot_networth(self.conn)
        row = self.conn.execute(
            "SELECT by_class->>%s AS p FROM networth_snapshot "
            "ORDER BY date DESC LIMIT 1",
            (reporting.SNAPSHOT_PROPERTY_KEY,)).fetchone()
        return float(row["p"])

    def test_an_unmarked_typed_mortgage_is_replaced_at_any_balance(self):
        for bal, typed in ((200000, -0.3 * 200000), (200000, -3 * 200000),
                           (0, -190000.0)):
            with self.subTest(bal=bal, typed=typed):
                self.conn.execute("DELETE FROM accounts WHERE id = 'mort'")
                write_config(self.conn, manual_assets=[
                    HOME, dict(HOME_TYPED, value=typed)])
                _linked(self.conn, "mort", "Home Loan", bal)
                nw = self._nw()
                self.assertEqual(nw["property_net"], 300000.0 - bal)
                self.assertEqual(self._snapshot_property(), 300000.0 - bal)
                self.assertTrue(nw["linked_mortgage"])
                self.assertEqual(nw["mortgage_note"],
                                 REPLACED.format("Home Loan Typed"))

    def test_a_second_loan_marked_separate_counts_everywhere(self):
        write_config(self.conn, manual_assets=[HOME, SECOND, SEPARATE])
        _linked(self.conn, "mort", "Home Loan", 200000)
        nw = self._nw()
        self.assertIn("Second Loan", [p["name"] for p in nw["property_items"]])
        want = 300000.0 + 100000.0 - 50000.0 - 200000.0
        self.assertEqual(nw["property_net"], want)
        self.assertEqual(self._snapshot_property(), want)
        self.assertEqual(self._plan_ids(), ["manual:second loan", "mort"])
        self.assertEqual(nw["mortgage_note"], COUNTED.format("Second Loan"))

    def test_the_marked_loan_is_in_every_month_since_it_was_recorded(self):
        _linked(self.conn, "mort", "Home Loan", 200000)
        write_config(self.conn, manual_assets=[HOME, SECOND])
        without = dict(self._nw()["full_trend"])
        write_config(self.conn, manual_assets=[HOME, SECOND, SEPARATE])
        withit = dict(self._nw()["full_trend"])
        for m in MONTHS:
            # it enters on its acquired_on month, before the link's first row
            gone = -50000.0 if m >= "2026-01" else 0.0
            self.assertEqual(round(withit[m] - without[m], 2), gone, m)
        # unmarked, it is in no month at all, as with no mark at all
        write_config(self.conn, manual_assets=[HOME, SECOND, SECOND_LOAN])
        self.assertEqual(dict(self._nw()["full_trend"]), without)

    def test_of_two_typed_loans_only_the_marked_one_counts(self):
        write_config(self.conn, manual_assets=[HOME, SECOND, HOME_TYPED,
                                               SEPARATE])
        _linked(self.conn, "mort", "Home Loan", 200000)
        nw = self._nw()
        names = [p["name"] for p in nw["property_items"]]
        self.assertNotIn("Home Loan Typed", names)
        self.assertIn("Second Loan", names)
        self.assertEqual(nw["property_net"],
                         300000.0 + 100000.0 - 200000.0 - 50000.0)
        self.assertEqual(self._plan_ids(), ["manual:second loan", "mort"])
        self.assertEqual(nw["mortgage_note"],
                         REPLACED.format("Home Loan Typed") + " "
                         + COUNTED.format("Second Loan"))

    def test_with_none_linked_the_mark_is_ignored_and_all_count(self):
        write_config(self.conn, manual_assets=[HOME, SECOND, HOME_TYPED,
                                               SEPARATE])
        nw = self._nw()
        self.assertEqual(nw["property_net"],
                         300000.0 + 100000.0 - 190000.0 - 50000.0)
        self.assertIsNone(nw["mortgage_note"])
        self.assertFalse(nw["linked_mortgage"])
        self.assertEqual(self._plan_ids(),
                         ["manual:home loan typed", "manual:second loan"])

    def test_a_zero_typed_mortgage_reads_as_before(self):
        zero = dict(HOME_TYPED, value=0)
        write_config(self.conn, manual_assets=[HOME, zero])
        nw = self._nw()
        self.assertIn(("Home Loan Typed", 0.0),
                      [(p["name"], p["value"]) for p in nw["property_items"]])
        self.assertEqual(self._plan_ids(), [])
        _linked(self.conn, "mort", "Home Loan", 200000)
        nw = self._nw()
        self.assertNotIn("Home Loan Typed",
                         [p["name"] for p in nw["property_items"]])
        self.assertEqual(self._plan_ids(), ["mort"])

    def test_a_month_recorded_before_the_link_keeps_the_typed_loan(self):
        # the nightly recording of a month before the link counted the
        # typed loan; linking later, and tonight's recording, leave it be
        write_config(self.conn, manual_assets=[HOME, HOME_TYPED])
        recorded = 300000.0 - 190000.0
        self.conn.execute(
            "INSERT INTO networth_snapshot (date, total, by_class) "
            "VALUES ('2025-12-20', 5000, %s)",
            (json.dumps({reporting.SNAPSHOT_PROPERTY_KEY: recorded}),))
        _linked(self.conn, "mort", "Home Loan", 200000)
        reporting.snapshot_networth(self.conn)
        full = dict(self._nw()["full_trend"])
        self.assertEqual(full["2025-12"], 5000.0 + recorded)
        self.assertEqual(full[MONTHS[-1]], 5000.0 + 300000.0 - 200000.0)
        row = self.conn.execute(
            "SELECT by_class->>%s AS p FROM networth_snapshot"
            " WHERE date = '2025-12-20'",
            (reporting.SNAPSHOT_PROPERTY_KEY,)).fetchone()
        self.assertEqual(float(row["p"]), recorded)

    def test_the_restore_keeps_the_mark_only_as_the_door_stores_it(self):
        cfg = {"manual_assets": [
            dict(SECOND_LOAN, separate_loan=True),
            dict(HOME_TYPED, separate_loan="yes"),
            dict(SECOND, separate_loan=True)]}
        restore.clean_manual_assets(cfg)
        self.assertEqual([a.get("separate_loan") for a in cfg["manual_assets"]],
                         [True, None, None])


class SettingsDoorKeepsTheMark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        cls.client.post("/api/signup", data={
            "email": f"sepl-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})

    def _post(self, rows):
        return self.client.post("/api/settings", json={"manual_assets": rows})

    def _stored(self):
        return {a["name"]: a.get("separate_loan") for a in
                self.client.get("/api/settings").json()["manual_assets"]}

    def test_an_older_client_saving_without_the_key_keeps_the_mark(self):
        loan = {"name": "Second Loan", "kind": "mortgage", "value": -50000}
        self.assertEqual(self._post([dict(loan, separate_loan=True)])
                         .status_code, 200)
        self.assertTrue(self._stored()["Second Loan"])
        # an older client knows nothing of the key: a value edit keeps it
        self.assertEqual(self._post([dict(loan, value=-49000)]).status_code,
                         200)
        self.assertTrue(self._stored()["Second Loan"])
        # a client that sends it false clears it
        self.assertEqual(self._post([dict(loan, separate_loan=False)])
                         .status_code, 200)
        self.assertFalse(self._stored()["Second Loan"])

    def _marks(self):
        return [(a["name"], a["value"], a.get("separate_loan") is True)
                for a in self.client.get("/api/settings").json()
                ["manual_assets"]]

    def test_stored_same_named_rows_keep_their_own_marks(self):
        # two loans of one name already stored, which the save refuses: a
        # save of the list as it stands, from any client, is refused in
        # words and no mark moves onto the other row
        from oikonome.db import tenancy
        from .util import write_config
        home = {"name": "Mortgage", "kind": "mortgage", "value": -190000}
        other = dict(home, value=-50000, separate_loan=True)
        conn = tenancy.tenant_connect(
            self.client.get("/api/me").json()["tenant_id"])
        try:
            write_config(conn, manual_assets=[home, other])
        finally:
            conn.close()
        for rows in ([home, dict(other, separate_loan=None)],
                     [dict(home, separate_loan=False), other]):
            r = self._post(rows)
            self.assertEqual(r.status_code, 400, r.text)
            self.assertIn("both named", r.json()["detail"])
            self.assertEqual([m for _n, _v, m in self._marks()],
                             [False, True])

    def test_an_older_client_reordering_unique_rows_keeps_each_mark(self):
        a = {"name": "Home Loan", "kind": "mortgage", "value": -190000}
        b = {"name": "Second Loan", "kind": "mortgage", "value": -50000}
        self.assertEqual(self._post([a, dict(b, separate_loan=True)])
                         .status_code, 200)
        self.assertEqual(self._post([b, a]).status_code, 200)
        self.assertEqual([(n, m) for n, _v, m in self._marks()],
                         [("Second Loan", True), ("Home Loan", False)])

    def test_the_mark_must_be_true_or_false(self):
        r = self._post([{"name": "Second Loan", "kind": "mortgage",
                         "value": -50000, "separate_loan": "yes"}])
        self.assertEqual(r.status_code, 400, r.text)

    def test_only_a_mortgage_row_carries_the_mark(self):
        self.assertEqual(self._post([{"name": "Car", "kind": "vehicle",
                                      "value": 9000, "separate_loan": True}])
                         .status_code, 200)
        self.assertFalse(self._stored()["Car"])


class BothClientsSayItTheSameWay(unittest.TestCase):
    def test_the_note_is_the_servers_and_the_mark_reads_alike(self):
        app = pathlib.Path(__file__).resolve().parents[2]
        web = (app / "webapp/src/pages/NetWorth.tsx").read_text()
        phone = (app / "mobile/src/app/networth.tsx").read_text()
        self.assertIn("{nw.mortgage_note}", web)
        self.assertIn("{d.mortgage_note}", phone)
        label = ('const SEPARATE_LOAN_LABEL = "This is a separate loan from '
                 'my linked mortgage";')
        for src in (web, phone):
            self.assertIn(label, src)
            # offered on mortgage rows, while a linked mortgage is counted
            self.assertIn('linkedMortgage && r.kind === "mortgage"', src)
            # every mortgage row is saved with its mark, true or false
            self.assertIn("separate_loan: a.separate_loan === true", src)
            # neither client words the replacement itself
            self.assertNotIn("takes its place", src)


if __name__ == "__main__":
    unittest.main()
