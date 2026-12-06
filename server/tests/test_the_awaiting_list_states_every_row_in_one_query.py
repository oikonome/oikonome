"""The awaiting-reimbursement list is whole and costs one query.

A household can flag thousands of charges in one bulk action. The list
door states each row's `left_amount` from the list's own query (no query
per row) and sends every awaiting row, oldest first: the clients count
the list and match deposits from it, so a row left out could never be
matched and every count beside `owed` would be short.
"""

import datetime as dt
import unittest
from unittest import mock

from oikonome.web import api, api_reimburse, data  # noqa: F401
from oikonome.web.schemas.reimburse import ReimbPending

from .util import add_txn, make_db, write_config


def _user(conn):
    tid = conn.execute(
        "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
    return {"tenant_id": tid, "user_id": "u", "role": "owner",
            "email": "o@example.com"}


class AwaitingListIsWholeTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.day = data.household_today(self.conn) - dt.timedelta(days=40)

    def test_left_amount_is_stated_without_a_query_per_row(self):
        conn, day = self.conn, self.day
        part = add_txn(conn, day, 130.0, "CLINIC VISIT", primary="MEDICAL")
        dep = add_txn(conn, day + dt.timedelta(days=2), -50.0,
                      "CLAIM PAYMENT", account="chk", primary="INCOME")
        untouched = add_txn(conn, day + dt.timedelta(days=1), 64.0,
                            "PHARMACY", primary="MEDICAL")
        waiting_deposit = add_txn(conn, day + dt.timedelta(days=3), -90.0,
                                  "EMPLOYER EXPENSES", account="chk",
                                  primary="INCOME")
        data.flag_reimbursement(conn, part, partial=True)
        data.link_reimbursements(conn, part, [dep], partial=True)
        data.flag_reimbursement(conn, untouched)
        data.flag_reimbursement(conn, waiting_deposit)
        conn.commit()
        want = {
            r["id"]: data.reimb_left(conn, dict(r))
            for r in data.pending_reimbursements(conn)}
        self.assertEqual(want, {part: 80.0, untouched: 64.0,
                                waiting_deposit: 90.0})
        conn.commit()
        with mock.patch.object(data, "reimb_left", side_effect=AssertionError(
                "the list asked the database again for one row")):
            out = api_reimburse.reimburse_pending(user=_user(conn))
        self.assertEqual({r["id"]: r["left_amount"] for r in out["pending"]},
                         want)

    def test_a_long_list_is_sent_whole_oldest_first(self):
        conn, day = self.conn, self.day
        n = 620
        ids = [add_txn(conn, day + dt.timedelta(days=i % 30), 20.0,
                       f"WORK TRIP {i}", primary="TRAVEL")
               for i in range(n)]
        conn.execute(
            "INSERT INTO reimburse_flags (txn_id) SELECT unnest(%s::text[])",
            (ids,))
        conn.commit()
        out = api_reimburse.reimburse_pending(user=_user(conn))
        got = [r["id"] for r in out["pending"]]
        self.assertEqual(len(got), n)
        self.assertEqual(set(got), set(ids))
        dates = [r["date"] for r in out["pending"]]
        self.assertEqual(dates, sorted(dates))
        self.assertEqual(out["owed"], 20.0 * n)
        self.assertEqual(out["oldest_label"], "waiting 40 days")

    def test_the_answer_has_no_count_apart_from_its_rows(self):
        conn = self.conn
        one = add_txn(conn, self.day, 35.0, "PARKING", primary="TRAVEL")
        data.flag_reimbursement(conn, one)
        conn.commit()
        out = api_reimburse.reimburse_pending(user=_user(conn))
        self.assertEqual([r["id"] for r in out["pending"]], [one])
        self.assertEqual(set(out), {"pending", "owed", "oldest_label"})
        self.assertEqual(set(ReimbPending.model_fields),
                         {"pending", "owed", "oldest_label"})


if __name__ == "__main__":
    unittest.main()
